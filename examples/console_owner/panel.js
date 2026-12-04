const path = "/owner/sign-in";

function node(tag, text) {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  return element;
}

export default [{
  id: "computer/owner-signin",
  title: "Secure sign-in",
  mount(root, context, signal) {
    const timers = [];
    async function load() {
      root.replaceChildren(node("p", "Checking sign-in requests…"));
      try {
        const { requests } = await context.request({ path }, signal);
        if (signal.aborted) return;
        root.replaceChildren();
        if (!requests.length) root.append(node("p", "No pending sign-in requests."));
        for (const card of requests) {
          const section = node("section");
          section.style.overflowWrap = "anywhere";
          section.append(node("h3", card.origin), node("p", card.requester + " · " + card.realm),
            node("p", "Job " + card.job), node("p", "Expires " + new Date(card.expires * 1000).toLocaleString()));
          root.append(section);
          if (card.phase !== "pending" || context.readOnly) {
            section.append(node("p", card.phase));
            continue;
          }
          const form = node("form");
          function field(label, type) {
            const wrapper = node("label", label);
            const input = node("input");
            input.type = type;
            input.style.cssText = "display:block;box-sizing:border-box;width:100%;min-width:0;min-height:44px;font:inherit";
            input.required = true;
            input.autocomplete = "off";
            wrapper.append(input);
            form.append(wrapper, node("br"));
            return input;
          }
          const username = card.username ? field("Username", "text") : null;
          const secret = field("Password or code", "password");
          const send = node("button", "Send once");
          send.style.cssText = "min-height:44px;padding:0 12px;border:1px solid currentColor;border-radius:4px;font:inherit";
          form.append(send);
          section.append(form);
          const expire = () => {
            if (form.isConnected) {
              form.reset();
              form.replaceWith(node("p", "Request expired."));
            }
          };
          timers.push(setTimeout(expire, Math.max(0, card.expires * 1000 - Date.now())));
          form.onsubmit = async event => {
            event.preventDefault();
            if (!form.isConnected) return;
            if (Date.now() >= card.expires * 1000) { expire(); return; }
            const body = { id: card.id, ticket: card.ticket, username: username?.value ?? null, secret: secret.value };
            form.reset();
            form.remove();
            try {
              await context.request({ path, method: "POST", body }, signal);
              section.append(node("p", "Delivered"));
            } catch {
              section.append(node("p", "Delivery unconfirmed. Refresh to check status."));
            }
          };
        }
      } catch {
        if (!signal.aborted) root.replaceChildren(node("p", "Sign-in requests unavailable."));
      }
    }
    void load();
    return { dispose() { timers.forEach(clearTimeout); root.replaceChildren(); } };
  },
}];
