//! UTC admission is host-owned. The worker never receives clock privileges.
use super::{BackendComputer, BackendError, ComputerKind, IncusBackend};
use BackendError::ClockUnsynced;
use std::time::{Duration, SystemTime, UNIX_EPOCH};
use tokio::{
    process::Command,
    time::{sleep, timeout},
};

// Reserve 500 ms of the two-second allowance for the reference clock.
const MAX_SKEW_MS: u64 = 1_500;
const DEADLINE: Duration = Duration::from_secs(10);

fn now_ms() -> Result<u64, BackendError> {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_err(|_| ClockUnsynced)?
        .as_millis()
        .try_into()
        .map_err(|_| ClockUnsynced)
}

// chronyc -c tracking uses a Unix timestamp for Ref time. A daemon can
// survive a long host sleep with an old reference still marked Normal.
fn reference(line: &str, now: u64) -> Option<u64> {
    let fields: Vec<_> = line.trim().split(',').collect();
    if fields.len() != 14
        || fields[13] != "Normal"
        // chrony's local reference can look synchronized without a real source.
        || matches!(fields[0], "00000000" | "7F7F0101")
        || !(1..=15).contains(&fields[2].parse::<u8>().ok()?)
    {
        return None;
    }
    let seconds = |index: usize| fields[index].parse::<f64>().ok().filter(|n| n.is_finite());
    let last_sync = seconds(3)?;
    let age = now as f64 / 1000.0 - last_sync;
    let uncertainty = seconds(4)?.abs() + seconds(10)?.abs() / 2.0 + seconds(11)?.abs();
    if !(0.0..=3600.0).contains(&age) || uncertainty > 0.5 {
        return None;
    }
    Some((last_sync * 1000.0) as u64)
}

async fn host_reference() -> Result<u64, BackendError> {
    loop {
        let result = Command::new("/usr/bin/chronyc")
            .args(["-n", "-c", "tracking"])
            .env("LC_ALL", "C")
            .kill_on_drop(true)
            .output()
            .await
            .map_err(|_| ClockUnsynced)?;
        if result.status.success()
            && let Ok(text) = std::str::from_utf8(&result.stdout)
            && let Some(sync) = reference(text, now_ms()?)
        {
            return Ok(sync);
        }
        sleep(Duration::from_millis(250)).await;
    }
}

struct Sample {
    before: u64,
    guest: u64,
    after: u64,
}

impl Sample {
    fn aligned(&self) -> bool {
        self.before <= self.after
            && self.guest.abs_diff(self.before) <= MAX_SKEW_MS
            && self.guest.abs_diff(self.after) <= MAX_SKEW_MS
    }
}

async fn read(backend: &IncusBackend, computer: &BackendComputer) -> Result<Sample, BackendError> {
    let before = now_ms()?;
    let bytes = backend
        .simple_in(
            backend.project_for(computer)?,
            "guest clock read",
            &[
                "exec",
                &computer.instance_name,
                "--",
                "/usr/bin/date",
                "-u",
                "+%s%3N",
            ],
        )
        .await
        .map_err(|_| ClockUnsynced)?;
    let after = now_ms()?;
    let guest = std::str::from_utf8(&bytes)
        .ok()
        .and_then(|v| v.trim().parse().ok())
        .ok_or(ClockUnsynced)?;
    Ok(Sample {
        before,
        guest,
        after,
    })
}

async fn synchronize(
    backend: &IncusBackend,
    computer: &BackendComputer,
    last_sync_ms: u64,
) -> Result<(), BackendError> {
    let sample = read(backend, computer).await?;
    let offset_ms = i128::from(sample.guest) - i128::from(sample.after);
    let instance = computer.instance_name.as_str();
    if sample.aligned() {
        tracing::info!(instance, %offset_ms, last_sync_ms, "guest UTC verified");
        return Ok(());
    }
    tracing::warn!(instance, %offset_ms, last_sync_ms, "guest UTC outside tolerance");
    // Never set time from guest input, or step on an ambiguous slow sample.
    if sample
        .after
        .checked_sub(sample.before)
        .is_none_or(|elapsed| elapsed > MAX_SKEW_MS)
    {
        return Err(ClockUnsynced);
    }
    let actual = backend.inspect_handle(computer).await?;
    if actual.kind != "virtual-machine" || actual.status != "Running" {
        return Err(ClockUnsynced);
    }
    let utc = now_ms()?;
    let set = format!("--set=@{}.{:03}", utc / 1000, utc % 1000);
    backend
        .simple_in(
            backend.project_for(computer)?,
            "guest clock step",
            &[
                "exec",
                instance,
                "--",
                "/usr/bin/date",
                "-u",
                &set,
                "+%s%3N",
            ],
        )
        .await
        .map_err(|_| ClockUnsynced)?;
    // A successful command is not proof. Read back independently. Never
    // repeat a step on a missing receipt or a failed verification.
    let verified = read(backend, computer).await?;
    if !verified.aligned() {
        return Err(ClockUnsynced);
    }
    tracing::info!(instance, %offset_ms, last_sync_ms, verified_at_ms = verified.after, "guest UTC corrected");
    Ok(())
}

pub(super) async fn ensure(
    backend: &IncusBackend,
    computer: &BackendComputer,
    kind: ComputerKind,
) -> Result<(), BackendError> {
    check_with(backend, computer, kind, host_reference()).await
}

async fn check_with(
    backend: &IncusBackend,
    computer: &BackendComputer,
    kind: ComputerKind,
    reference: impl Future<Output = Result<u64, BackendError>>,
) -> Result<(), BackendError> {
    let deadline = DEADLINE.min(Duration::from_secs(backend.config.ready_timeout_seconds));
    let result = timeout(deadline, async {
        let sync = reference.await?;
        // Containers use host CLOCK_REALTIME. Never issue a set in a container.
        if kind == ComputerKind::Container {
            return Ok(());
        }
        let actual = backend.inspect_handle(computer).await?;
        if actual.kind != "virtual-machine" || actual.status != "Running" {
            return Err(ClockUnsynced);
        }
        synchronize(backend, computer, sync).await
    })
    .await
    .unwrap_or(Err(ClockUnsynced));
    if matches!(result, Err(ClockUnsynced)) {
        tracing::warn!(
            instance = computer.instance_name,
            "clock_unsynced: guest admission refused"
        );
    }
    result
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn host_reference_must_be_synchronized_recent_and_accurate() {
        let fresh = "ABC,10.0.0.1,3,1798361866.9,0.0001,0,0,0,0,0,0.001,0.002,64,Normal";
        let now = 1798361880000;
        assert_eq!(reference(fresh, now), Some(1798361866900));
        assert_eq!(reference(fresh, now + 54 * 86_400_000), None);
        for bad in [
            "".to_owned(),
            fresh.replace("Normal", "Not synchronised"),
            fresh.replace("ABC", "7F7F0101"),
            fresh.replace("0.0001", "nan"),
            fresh.replace("0.002", "0.501"),
            fresh.replace("0.0001", "-1.8"),
            fresh.replace(",3,", ",0,"),
        ] {
            assert_eq!(reference(&bad, now), None);
        }
    }

    #[cfg(unix)]
    #[tokio::test]
    async fn resumed_vm_is_stepped_once_and_read_back_before_admission() {
        use crate::backend::tests::write_incus_fixture;
        let dir = tempfile::tempdir().unwrap();
        let launcher = write_incus_fixture(
            dir.path(),
            r#"
import json, sys, time
from pathlib import Path
root = Path(__file__).parent
mode = (root/'mode').read_text()
args = sys.argv[1:]
assert args[:3] == ['--force-local', '--project', 'computers']
if args[3] == 'list':
    print(json.dumps([dict(name='mc-1234567890abcdef', status='Running',
        type='container' if mode == 'wrong-kind' else 'virtual-machine',
        config={'volatile.uuid': 'incarnation','user.meerkat-computer.managed':'1',
            'user.meerkat-computer.id':'1234567890abcdef','user.meerkat-computer.owner':'owner'})]))
    sys.exit(0)
assert args[3:8] == ['exec','mc-1234567890abcdef','--','/usr/bin/date','-u']
with (root/'calls').open('a') as f:
    if args[8].startswith('--set=@'):
        f.write('step\n')
        if mode == 'denied': sys.exit(1)
        if mode in ('resume', 'ahead'): (root/'mode').write_text('correct')
        assert abs(float(args[8].split('@')[1]) - time.time()) < 2
    else:
        assert args[8] == '+%s%3N'
        f.write('read\n')
offset = {'correct': 0, 'ahead': 3600000}.get(mode, -54 * 86400000)
print(int(time.time()*1000) + offset)
"#,
        );
        let backend = IncusBackend::new(crate::config::PoolConfig {
            incus_binary: launcher.to_string_lossy().into_owned(),
            ready_timeout_seconds: 2,
            ..crate::backend::tests::pool()
        })
        .unwrap();
        let computer = BackendComputer {
            instance_name: "mc-1234567890abcdef".into(),
            computer_id: "1234567890abcdef".into(),
            ownership_id: "owner".into(),
            instance_id: "incarnation".into(),
            worker_url: String::new(),
            incus_project: None,
        };
        let calls = dir.path().join("calls");
        let vm = ComputerKind::VirtualMachine;
        for (mode, ok, expected) in [
            ("resume", true, "read\nstep\nread\n"),
            ("ahead", true, "read\nstep\nread\n"),
            ("correct", true, "read\n"),
            ("denied", false, "read\nstep\n"),
            ("no-op", false, "read\nstep\nread\n"),
            ("wrong-kind", false, ""),
        ] {
            std::fs::write(dir.path().join("mode"), mode).unwrap();
            std::fs::write(&calls, "").unwrap();
            let result = check_with(&backend, &computer, vm, async { now_ms() }).await;
            assert_eq!(result.is_ok(), ok, "{mode}: {result:?}");
            assert_eq!(std::fs::read_to_string(&calls).unwrap(), expected);
        }
        check_with(&backend, &computer, ComputerKind::Container, async {
            now_ms()
        })
        .await
        .unwrap();
        let missing = check_with(&backend, &computer, vm, std::future::pending()).await;
        assert!(matches!(missing, Err(ClockUnsynced)));
        assert_eq!(std::fs::read_to_string(calls).unwrap(), "");
    }
}
