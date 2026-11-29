import { icon } from "./icons.js";

let confirmationDialogId = 0;

export function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (character) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  })[character]);
}

export function query(selector, root = document) {
  return root.querySelector(selector);
}

export function queryAll(selector, root = document) {
  return Array.from(root.querySelectorAll(selector));
}

export function element(tagName, attributes = {}, children = []) {
  const node = document.createElement(tagName);
  for (const [name, value] of Object.entries(attributes)) {
    if (value == null || value === false) continue;
    if (name === "className") {
      node.className = value;
    } else if (name === "text") {
      node.textContent = value;
    } else if (name.startsWith("on") && typeof value === "function") {
      node.addEventListener(name.slice(2).toLowerCase(), value);
    } else if (value === true) {
      node.setAttribute(name, "");
    } else {
      node.setAttribute(name, String(value));
    }
  }
  node.append(...(Array.isArray(children) ? children : [children]).filter((child) => child != null));
  return node;
}

export function humanDuration(seconds) {
  // Media durations, shown beside values the server formatted, so this matches
  // `human_duration` in app/audio.py exactly and drops seconds at the hour
  // scale the same way it does.
  const total = Math.max(0, Math.round(Number(seconds) || 0));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const rest = total % 60;
  if (hours) return `${hours}h ${String(minutes).padStart(2, "0")}m`;
  return `${minutes}m ${String(rest).padStart(2, "0")}s`;
}


export function exactDuration(seconds) {
  // Config figures the reader is meant to subtract, so this never drops a
  // unit the way humanDuration does at the hour scale. A limit of 1h 30m, a
  // usable 1h 29m 30s and a headroom of 30s have to agree on screen.
  const total = Math.max(0, Math.round(Number(seconds) || 0));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const rest = total % 60;
  const parts = [];
  if (hours) parts.push(`${hours}h`);
  if (minutes) parts.push(`${minutes}m`);
  if (rest || !parts.length) parts.push(`${rest}s`);
  return parts.join(" ");
}


export function waitingMessage(createdAt, now = Date.now() / 1000) {
  // A queued job with no worker says how long it has waited, so a stuck queue
  // reads differently from one that just started. Whole minutes from the
  // job's own created_at; under a minute, or with no stamp, the bare sentence.
  const minutes = Math.floor((Number(now) - Number(createdAt)) / 60);
  if (!Number.isFinite(minutes) || minutes < 1) return "Waiting for a worker";
  return `Waiting for a worker · ${minutes} min`;
}


function calendarDay(seconds) {
  return new Intl.DateTimeFormat(undefined, { dateStyle: "medium" }).format(new Date(seconds * 1000));
}


export function chapterMarks(track) {
  // A podcast episode's release date, and the chapter's latest finished send.
  // "Sent" is history, not presence: a chapter removed from the Tonie by hand
  // stays marked.
  const marks = [];
  if (track.published) {
    marks.push(element("span", { className: "chapter-released", text: `Released ${calendarDay(track.published)}` }));
  }
  if (track.sent) {
    const day = calendarDay(track.sent.at);
    const tonie = track.sent.tonie || "a Tonie";
    marks.push(element("span", {
      className: "status-stamp chapter-sent",
      "data-status": "sent",
      title: `Sent to ${tonie} on ${day}`,
      text: `Sent · ${tonie} · ${day}`,
    }));
  }
  return marks;
}


export function tonieLabel(tonie) {
  // A Tonie name is unique inside a household and nowhere else, so a name on
  // its own can describe two different boxes. Every screen that names a Tonie
  // in a picker or a destructive dialog uses this, because "Remove 6 chapters
  // from Bedtime" is not a question anyone with two households can answer.
  const household = tonie?.householdName ? ` · ${tonie.householdName}` : "";
  return `${tonie?.name || "Creative Tonie"}${household}`;
}

export function tonieMonogram(name) {
  const words = String(name || "").trim().split(/\s+/).filter(Boolean);
  return words.slice(0, 2).map((word) => word[0]?.toUpperCase() || "").join("") || "CT";
}

export function tonieJacket(tonie, className = "") {
  // The figure's own picture is the one thing a parent and a child both
  // recognise instantly, and it is the only difference between two boxes the
  // Tonie Cloud is happy to call "Creative Tonie" twice. alt is empty on
  // purpose: the name always sits beside it, so describing the image again
  // would make a screen reader say the same thing twice.
  const classes = ["tonie-jacket", className].filter(Boolean).join(" ");
  if (tonie?.imageUrl) {
    return element("img", {
      className: classes,
      src: tonie.imageUrl,
      alt: "",
      loading: "lazy",
    });
  }
  return element("span", {
    className: `${classes} tonie-jacket-fallback`,
    text: tonieMonogram(tonie?.name),
    "aria-hidden": "true",
  });
}

export function replace(host, ...children) {
  host.replaceChildren(...children.flat().filter((child) => child != null));
  return host;
}

// A link target from the server is only used when it is http(s); a
// `javascript:` URL in a href would run script on click.
export function safeHttpUrl(url) {
  if (!url) return null;
  try {
    const parsed = new URL(url, globalThis.location?.href);
    return parsed.protocol === "http:" || parsed.protocol === "https:" ? url : null;
  } catch {
    return null;
  }
}

// The one page shown when the identity proxy ends the session (any API 401).
export function showSessionEnded(workspace, reload = () => window.location.reload()) {
  const mark = element("span", { className: "route-pending-mark", "aria-hidden": "true" });
  mark.innerHTML = icon("brand");
  const button = element("button", { type: "button", className: "button button-primary", text: "Reload" });
  button.addEventListener("click", reload);
  replace(workspace, element("section", { className: "route-pending", "aria-labelledby": "session-ended-title" }, [
    mark,
    element("h1", { id: "session-ended-title", text: "Your session ended." }),
    element("p", { text: "Reload to sign in again." }),
    button,
  ]));
  announce("Your session ended. Reload to sign in again.", { assertive: true });
  return button;
}

export function moveItem(items, index, offset) {
  const next = [...items];
  const target = index + offset;
  if (index < 0 || index >= next.length || target < 0 || target >= next.length) return next;
  const [item] = next.splice(index, 1);
  next.splice(target, 0, item);
  return next;
}

export function announce(message, { assertive = false } = {}) {
  const region = document.getElementById("liveRegion");
  if (!region) return;
  region.setAttribute("aria-live", assertive ? "assertive" : "polite");
  region.textContent = "";
  window.requestAnimationFrame(() => {
    region.textContent = String(message);
  });
}

export function notify(message, { kind = "info", timeout = 5000 } = {}) {
  const host = document.getElementById("notifications");
  if (!host) {
    announce(message, { assertive: kind === "failure" });
    return null;
  }

  const notice = element("div", {
    className: "notification",
    role: kind === "failure" ? "alert" : "status",
    "data-kind": kind,
  });
  const symbol = element("span", { className: "notification-icon", "aria-hidden": "true" });
  symbol.innerHTML = icon(kind === "failure" ? "alert" : kind === "success" ? "check" : "info");
  const copy = element("span", { className: "notification-copy", text: message });
  const close = element("button", {
    type: "button",
    className: "icon-button notification-close",
    "aria-label": "Dismiss notification",
    onclick: () => notice.remove(),
  });
  close.innerHTML = icon("close");
  notice.append(symbol, copy, close);
  host.append(notice);
  announce(message, { assertive: kind === "failure" });

  if (timeout > 0) window.setTimeout(() => notice.remove(), timeout);
  return notice;
}

export function rememberFocus(root = document) {
  const active = document.activeElement;
  if (!active || !root.contains(active)) return null;
  return {
    id: active.id || "",
    key: active.getAttribute("data-focus-key") || "",
    name: active.getAttribute("name") || "",
    selectionStart: typeof active.selectionStart === "number" ? active.selectionStart : null,
    selectionEnd: typeof active.selectionEnd === "number" ? active.selectionEnd : null,
  };
}

function matchingAttribute(root, name, value) {
  if (!value) return null;
  return queryAll(`[${name}]`, root).find((node) => node.getAttribute(name) === value) || null;
}

export function restoreFocus(token, { root = document, fallback = null } = {}) {
  let target = null;
  if (token?.id) target = document.getElementById(token.id);
  if (!target && token?.key) target = matchingAttribute(root, "data-focus-key", token.key);
  if (!target && token?.name) target = matchingAttribute(root, "name", token.name);
  // A disabled element cannot take focus. Treat it the same as no match at
  // all rather than calling focus() on it, which is a no-op in a real
  // browser and would silently strand focus on nothing.
  if (target?.disabled) target = null;
  if (!target) target = fallback;
  if (!target || typeof target.focus !== "function") return false;
  target.focus({ preventScroll: true });
  if (token?.selectionStart != null && typeof target.setSelectionRange === "function") {
    target.setSelectionRange(token.selectionStart, token.selectionEnd);
  }
  return true;
}

export function withFocusRestored(render, options = {}) {
  const token = rememberFocus(options.root || document);
  const result = render();
  restoreFocus(token, options);
  return result;
}

export function setBusy(host, busy, label = "Working") {
  host.setAttribute("aria-busy", String(Boolean(busy)));
  if (busy) host.setAttribute("aria-label", label);
  else host.removeAttribute("aria-label");
}

export function snapshotRefreshOutcome(snapshot, resource) {
  const stale = Boolean(snapshot?.stale?.includes(resource));
  return { stale, error: stale ? snapshot?.errors?.[resource] || null : null };
}

export function createMutationController({
  root,
  reload,
  onReloaded = () => {},
  onStale = () => {},
  signal = null,
}) {
  let pending = false;

  function controlsDisabled(disabled) {
    root.querySelectorAll("[data-collection-mutation]").forEach((control) => {
      if (control.tagName === "A") {
        control.setAttribute("aria-disabled", String(disabled));
        control.tabIndex = disabled ? -1 : 0;
      } else {
        control.disabled = disabled;
      }
    });
    root.querySelectorAll("[data-track-name]").forEach((row) => {
      row.draggable = !disabled;
    });
    setBusy(root, disabled, "Saving collection changes");
  }

  async function run(operation) {
    if (pending || signal?.aborted) return false;
    pending = true;
    controlsDisabled(true);
    try {
      const result = await operation();
      if (signal?.aborted) return false;
      return result;
    } catch (error) {
      if (signal?.aborted) return false;
      try {
        const truth = await reload();
        if (!signal?.aborted) onReloaded(truth);
      } catch (reloadError) {
        if (!signal?.aborted) onStale(reloadError);
      }
      throw error;
    } finally {
      pending = false;
      if (!signal?.aborted) controlsDisabled(false);
    }
  }

  return {
    run,
    sync: () => controlsDisabled(pending),
    get pending() { return pending; },
  };
}

export function createPersistentAudioPlayer({
  host,
  notifyFailure = (message) => notify(message, { kind: "failure", timeout: 0 }),
} = {}) {
  if (!host) throw new Error("The persistent audio player host is missing.");
  const label = element("strong", { id: "audioTrackLabel", text: "No chapter selected" });
  // A phone shows the mark alone; the label stays in the DOM, visually hidden.
  const dismissMark = element("span", { className: "audio-dismiss-mark", "aria-hidden": "true" });
  dismissMark.innerHTML = icon("close");
  const dismiss = element("button", {
    type: "button",
    className: "button button-secondary audio-dismiss",
    "aria-label": "Dismiss chapter player",
  }, [dismissMark, element("span", { className: "audio-dismiss-label", text: "Dismiss" })]);
  const heading = element("div", { className: "audio-player-heading" }, [
    element("div", {}, [element("span", { className: "audio-player-caption", text: "Now previewing" }), label]),
    dismiss,
  ]);
  const audio = element("audio", {
    id: "persistentAudioPlayer",
    controls: true,
    preload: "metadata",
    "aria-labelledby": "audioTrackLabel",
  });

  function reserveWorkspace(visible) {
    document.body?.classList.toggle("audio-player-visible", visible);
  }

  function dismissPlayer() {
    audio.pause();
    audio.currentTime = 0;
    audio.removeAttribute("src");
    audio.load();
    label.textContent = "No chapter selected";
    host.removeAttribute("aria-label");
    host.hidden = true;
    reserveWorkspace(false);
  }

  dismiss.addEventListener("click", dismissPlayer);
  replace(host, heading, audio);

  return {
    play({ src, label: trackLabel }) {
      host.hidden = false;
      reserveWorkspace(true);
      label.textContent = trackLabel;
      host.setAttribute("aria-label", `Audio player: ${trackLabel}`);
      audio.setAttribute("aria-label", `Chapter preview: ${trackLabel}`);
      audio.src = src;
      audio.setAttribute("src", src);
      const started = audio.play();
      if (started?.catch) {
        started.catch(() => notifyFailure("Playback could not start automatically. Use the audio player controls to try again."));
      }
    },
    dismiss: dismissPlayer,
  };
}

export function showConfirmDialog({
  title,
  message,
  confirmLabel,
  cancelLabel = "Cancel",
  destructive = false,
  // One subject, or several. A destructive confirmation that only names its
  // target cannot be answered when two Creative Tonies share a name, which is
  // the state the Tonie Cloud ships them in.
  subject = null,
}) {
  const host = document.getElementById("dialogHost");
  if (!host) return Promise.resolve(false);

  return new Promise((resolve) => {
    confirmationDialogId += 1;
    const titleId = `confirmation-title-${confirmationDialogId}`;
    const dialog = element("dialog", {
      className: "confirmation-dialog",
      "aria-labelledby": titleId,
    });
    const heading = element("h2", { id: titleId, text: title });
    const copy = element("p", { text: message });
    const actions = element("div", { className: "dialog-actions" });
    const cancel = element("button", { type: "button", className: "button button-secondary", text: cancelLabel });
    const confirm = element("button", {
      type: "button",
      className: destructive ? "button button-danger" : "button button-primary",
      text: confirmLabel,
    });

    const finish = (answer) => {
      dialog.close();
      dialog.remove();
      resolve(answer);
    };
    cancel.addEventListener("click", () => finish(false));
    confirm.addEventListener("click", () => finish(true));
    dialog.addEventListener("cancel", (event) => {
      event.preventDefault();
      finish(false);
    });

    const subjects = subject ? (Array.isArray(subject) ? subject : [subject]) : [];
    const subjectNode = subjects.length
      ? element("ul", { className: "dialog-subjects" }, subjects.map((item) => (
        element("li", {}, [
          tonieJacket(item, "dialog-subject-jacket"),
          element("div", {}, [
            element("strong", { text: item.name || "Creative Tonie" }),
            item.detail ? element("small", { text: item.detail }) : null,
          ].filter(Boolean)),
        ])
      )))
      : null;

    actions.append(cancel, confirm);
    dialog.append(heading, copy);
    if (subjectNode) dialog.append(subjectNode);
    dialog.append(actions);
    host.append(dialog);
    dialog.showModal();
    cancel.focus();
  });
}
