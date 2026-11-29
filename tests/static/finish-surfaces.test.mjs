import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

import { showSessionEnded } from "../../app/static/shared.js";
import {
  buildTonieChapterPayload,
  createTonieMutation,
  tonieLoadView,
} from "../../app/static/tonies.js";
import {
  activityAction,
  activityFacts,
  activityHistory,
  retryActivityJob,
} from "../../app/static/activity.js";
import {
  createSettingsScreen,
  credentialView,
  formatSize,
  settingsFacts,
  toolPresentation,
} from "../../app/static/settings.js";


class TinyElement {
  constructor(tagName = "div") {
    this.tagName = tagName.toUpperCase();
    this.childNodes = [];
    this.parentNode = null;
    this.attributes = new Map();
    this.listeners = new Map();
    this.className = "";
    this.dataset = {};
    this.hidden = false;
    this.disabled = false;
    this.value = "";
  }

  append(...children) {
    for (const child of children) {
      if (child?.parentNode) {
        child.parentNode.childNodes = child.parentNode.childNodes.filter((item) => item !== child);
      }
      if (child && typeof child !== "string") child.parentNode = this;
      this.childNodes.push(child);
    }
  }

  replaceChildren(...children) {
    this.childNodes.forEach((child) => {
      if (child && typeof child !== "string") child.parentNode = null;
    });
    this.childNodes = [];
    this.append(...children);
  }

  setAttribute(name, value) {
    this.attributes.set(name, String(value));
  }

  removeAttribute(name) {
    this.attributes.delete(name);
  }

  addEventListener(name, listener) {
    this.listeners.set(name, listener);
  }

  querySelector(selector) {
    if (selector === "span:last-child") {
      return [...this.childNodes].reverse().find((node) => node?.tagName === "SPAN") || null;
    }
    return null;
  }

  focus() {}
}


function descendants(root) {
  return [root, ...(root?.childNodes || []).flatMap(descendants)];
}


function textOf(node) {
  return [node?.textContent || "", ...(node?.childNodes || []).map(textOf)].join("");
}


test("Tonie chapter payload carries the title-aware canonical base", () => {
  const tonie = {
    householdId: "house-1",
    id: "tonie-1",
    chapters: [
      { id: "chapter-a", title: "One", seconds: 60 },
      { id: "chapter-b", title: "Two", seconds: 70 },
    ],
  };

  assert.deepEqual(buildTonieChapterPayload(tonie, [
    { id: "chapter-b", title: "Renamed" },
    { id: "chapter-a", title: "One" },
  ]), {
    base: [
      { id: "chapter-a", title: "One" },
      { id: "chapter-b", title: "Two" },
    ],
    chapters: [
      { id: "chapter-b", title: "Renamed" },
      { id: "chapter-a", title: "One" },
    ],
  });
});

test("Tonie mutation locks competing saves and reloads remote truth after failure", async () => {
  const pending = [];
  const reloads = [];
  let rejectSave;
  const tonie = { householdId: "house 1", id: "fox/1", chapters: [{ id: "a", title: "One" }] };
  const mutation = createTonieMutation({
    request: async () => new Promise((resolve, reject) => { rejectSave = reject; }),
    reload: async () => reloads.push("truth") || [{ id: "current" }],
    setPending: (value) => pending.push(value),
  });

  const first = mutation.save(tonie, [{ id: "a", title: "Renamed" }]);
  assert.equal(await mutation.save(tonie, []), false);
  rejectSave(new Error("stale write"));
  await assert.rejects(first, /stale write/);

  assert.deepEqual(pending, [true, false]);
  assert.deepEqual(reloads, ["truth"]);
});


test("Tonie mutation reports whether remote truth was actually reloaded", async () => {
  const tonie = { householdId: "house-1", id: "fox-1", chapters: [] };
  const reloaded = createTonieMutation({
    request: async () => { throw new Error("save refused"); },
    reload: async () => [],
  });
  await assert.rejects(reloaded.save(tonie, []), (error) => {
    assert.equal(error.message, "save refused");
    assert.equal(error.remoteReloaded, true);
    assert.equal(error.reloadError, null);
    return true;
  });

  const stale = createTonieMutation({
    request: async () => { throw new Error("save refused"); },
    reload: async () => { throw new Error("read refused"); },
  });
  await assert.rejects(stale.save(tonie, []), (error) => {
    assert.equal(error.message, "save refused");
    assert.equal(error.remoteReloaded, false);
    assert.equal(error.reloadError.message, "read refused");
    return true;
  });
});


test("Tonie load presentation distinguishes loading, empty, failed, and stale data", () => {
  assert.deepEqual(tonieLoadView({ state: "loading", tonies: [], error: "" }), { kind: "loading", stale: false });
  assert.deepEqual(tonieLoadView({ state: "loaded", tonies: [], error: "" }), { kind: "empty", stale: false });
  assert.deepEqual(tonieLoadView({ state: "failed", tonies: [], error: "Login failed" }), { kind: "failed", stale: false });
  assert.deepEqual(tonieLoadView({ state: "failed", tonies: [{ id: "fox-1" }], error: "Read failed" }), { kind: "loaded", stale: true });
});


test("Activity opens the collection after preparation and after a failed push", () => {
  assert.deepEqual(activityAction({
    id: 11,
    kind: "prepare_url",
    status: "done",
    result: { slug: "night-stories" },
    retryable: false,
  }), {
    kind: "collection",
    href: "/collection/night-stories",
    label: "Open collection",
    guidance: "",
  });
  assert.deepEqual(activityAction({
    id: 12,
    kind: "push",
    status: "failed",
    payload: { sources: [{ slug: "night-stories", files: ["one.mp3"] }] },
    retryable: false,
  }), {
    kind: "collection",
    href: "/collection/night-stories",
    label: "Open collection",
    guidance: "Some chapters may already be on the Tonie. Open the Tonie, check what landed, then send only the rest.",
  });
});


test("a failed single-collection push still links to its collection", () => {
  const action = activityAction({
    kind: "push",
    status: "failed",
    payload: { sources: [{ slug: "night-stories", files: ["one.mp3"] }] },
  });

  assert.equal(action.href, "/collection/night-stories");
});


test("a failed multi-collection push offers no single collection link", () => {
  const several = activityAction({
    kind: "push",
    status: "failed",
    payload: { sources: [{ slug: "night-stories" }, { slug: "sea-tales" }] },
  });

  assert.equal(several.kind, "none");

  // The positive control belongs in the same test. Without it this passes just
  // as well against an implementation that never reads `payload.sources` and so
  // offers no link for any push at all.
  const one = activityAction({
    kind: "push",
    status: "failed",
    payload: { sources: [{ slug: "night-stories" }] },
  });

  assert.equal(one.kind, "collection");
});


test("Activity only offers a collection link for LibriVox work whose collection is forged", () => {
  assert.equal(activityAction({
    kind: "librivox",
    status: "done",
    collection_stage: "forged",
    result: { slug: "ready-book" },
  }).kind, "collection");
  assert.deepEqual(activityAction({
    kind: "librivox",
    status: "done",
    collection_stage: "extracted",
    result: { slug: "legacy-book" },
  }), { kind: "none", href: "", label: "", guidance: "" });
});


test("Activity consumes only chronological history from the refresh snapshot", () => {
  const snapshot = {
    jobs: [{ id: 3 }, { id: 1 }],
    history: [{ id: 50 }, { id: 49 }],
  };
  assert.deepEqual(activityHistory(snapshot), [{ id: 50 }, { id: 49 }]);

  const refreshSource = readFileSync(new URL("../../app/static/refresh.js", import.meta.url), "utf8");
  assert.match(refreshSource, /api\/jobs\/history/);
});


test("Activity facts carry type and job number, not the phase or status the stamp already shows", () => {
  assert.deepEqual(activityFacts({
    id: 12,
    kind: "prepare_url",
    phase: "forging",
    status: "running",
    created_at: 100,
    updated_at: 200,
  }), [
    ["Type", "URL preparation"],
    ["Job", "#12"],
  ]);
});


test("Activity retry appends through the server and refreshes history", async () => {
  const calls = [];
  const refreshed = [];
  const created = await retryActivityJob(31, {
    request: async (...args) => {
      calls.push(args);
      return { id: 47, status: "queued" };
    },
    refresh: { request: async () => refreshed.push("refresh") || { jobs: [{ id: 47 }, { id: 31 }] } },
  });

  assert.deepEqual(calls, [["/api/jobs/31/retry", { method: "POST" }]]);
  assert.deepEqual(refreshed, ["refresh"]);
  assert.deepEqual(created, { id: 47, status: "queued" });
});


test("Settings credential view makes environment precedence explicit", () => {
  assert.deepEqual(credentialView({
    configured: true,
    source: "environment",
    username: "family@example.com",
  }), {
    state: "configured",
    label: "Configured",
    sourceLabel: "Environment variables",
    username: "family@example.com",
    fieldsDisabled: true,
    saveLabel: "Save local credentials",
    explanation: "Environment credentials are active. Local values cannot override them.",
  });
  assert.equal(credentialView({ configured: false, source: "none", username: "" }).state, "unconfigured");
  assert.equal(credentialView({ configured: true, source: "saved", username: "saved@example.com" }).saveLabel, "Replace local credentials");
  assert.equal(credentialView({ configured: true }, { state: "connected" }).label, "Connected");
  assert.equal(credentialView({ configured: true }, { state: "failed" }).label, "Connection failed");
  assert.deepEqual(credentialView({
    configured: false,
    source: "environment",
    username: "partial@example.com",
  }), {
    state: "unconfigured",
    label: "Unconfigured",
    sourceLabel: "Environment variables",
    username: "partial@example.com",
    fieldsDisabled: true,
    saveLabel: "Save local credentials",
    explanation: "Environment credentials are incomplete. Set both TONIES_USERNAME and TONIES_PASSWORD before TonieFi can connect.",
  });
});


test("Settings facts derive usable headroom and tool status from server truth", () => {
  assert.deepEqual(settingsFacts({
    build: "bd9d91b",
    build_url: "https://github.com/loubylabs/Toniefi/commit/bd9d91b4f5",
    library_dir: "/library",
    tonie_limit_seconds: 5400,
    usable_limit_seconds: 5370,
    tonie_limit_human: "1h 30m",
    tools: { ffmpeg: true, ffprobe: false },
  }), {
    build: "bd9d91b",
    buildUrl: "https://github.com/loubylabs/Toniefi/commit/bd9d91b4f5",
    limit: "1h 30m",
    usable: "1h 29m 30s",
    headroom: "30s",
    libraryPath: "/library",
    storage: null,
    tools: [
      { name: "ffmpeg", available: true },
      { name: "ffprobe", available: false },
    ],
  });
  assert.deepEqual(toolPresentation({ name: "ffmpeg", available: true }), {
    icon: "check",
    label: "Available",
    state: "available",
  });
  assert.deepEqual(toolPresentation({ name: "ffprobe", available: false }), {
    icon: "alert",
    label: "Missing",
    state: "missing",
  });
});


test("Settings facts hide the library path and show storage in multi-user mode", () => {
  const facts = settingsFacts({
    library_dir: null,
    storage: { used_bytes: 3435973837, quota_bytes: 21474836480 },
  });
  assert.equal(facts.libraryPath, null);
  assert.equal(facts.storage, "3.2 GB of 20 GB used");
  assert.equal(
    settingsFacts({ library_dir: null, storage: { used_bytes: 2048, quota_bytes: null } }).storage,
    "2.0 KB used",
  );
  const home = settingsFacts({ library_dir: "/library", storage: null });
  assert.equal(home.libraryPath, "/library");
  assert.equal(home.storage, null);
});


function renderSettingsWith(extra) {
  const originalDocument = globalThis.document;
  globalThis.document = {
    activeElement: null,
    createElement: (tagName) => new TinyElement(tagName),
    getElementById: () => null,
  };
  const workspace = new TinyElement("main");
  const status = {
    build: "bd9d91b",
    credentials: { configured: true, source: "saved", username: "me@example.com" },
    tonie_limit_seconds: 5400,
    usable_limit_seconds: 5370,
    tools: {},
    ...extra,
  };
  const refresh = {
    snapshot: { status },
    subscribe: () => () => {},
    request: async () => ({ status, stale: [], errors: {} }),
  };
  try {
    createSettingsScreen({ request: async () => ({}), refresh })({
      workspace,
      signal: new AbortController().signal,
    });
    const nodes = descendants(workspace);
    return {
      nodes,
      text: textOf(workspace),
      section: nodes.find((node) => node.className === "settings-section user-settings"),
      signOut: nodes.find((node) => node.tagName === "A" && node.textContent === "Sign out"),
    };
  } finally {
    globalThis.document = originalDocument;
  }
}


const PLAIN = /stored as plain text in TonieFi's local SQLite database/;
const PLAIN_FORM = /stored as plain text in the local SQLite database\. Protect access/;


test("Settings leads with an Account block in multi-user mode", () => {
  const view = renderSettingsWith({
    user: { email: "a@example.com" },
    logout_url: "https://proxy.example.com/logout",
    library_dir: null,
  });
  assert.equal(view.section.hidden, false);
  assert.match(textOf(view.section), /a@example\.com/);
  assert.equal(view.signOut.attributes.get("href"), "https://proxy.example.com/logout");
  const sections = view.nodes.filter((node) => String(node.className).startsWith("settings-section "));
  assert.equal(sections[0], view.section);
});


test("the Account block shows the email only without a usable logout URL", () => {
  for (const logout_url of [null, "javascript:alert(1)"]) {
    const view = renderSettingsWith({ user: { email: "a@example.com" }, logout_url, library_dir: null });
    assert.match(textOf(view.section), /a@example\.com/);
    assert.equal(view.signOut, undefined);
  }
});


test("home Settings has no Account block", () => {
  const view = renderSettingsWith({ user: null, logout_url: null, library_dir: "/library" });
  assert.equal(view.section, undefined);
  assert.equal(view.nodes.some((node) => node.attributes?.get("aria-labelledby") === "user-settings-title"), false);
  assert.equal(view.signOut, undefined);
});


test("Settings says the password is encrypted in multi-user mode and plain text at home", () => {
  const hosted = renderSettingsWith({ user: { email: "a@example.com" }, library_dir: null });
  assert.match(hosted.text, /Your myTonies password is stored encrypted on this server\. Only you can use it\./);
  assert.match(hosted.text, /Your myTonies password is stored encrypted on this server\./);
  assert.doesNotMatch(hosted.text, PLAIN);
  assert.doesNotMatch(hosted.text, PLAIN_FORM);

  const home = renderSettingsWith({ user: null, library_dir: "/library" });
  assert.match(home.text, PLAIN);
  assert.match(home.text, PLAIN_FORM);
  assert.doesNotMatch(home.text, /stored encrypted/);
});


test("credentialView words the saved-credentials line by mode", () => {
  const saved = { configured: true, source: "saved", username: "x" };
  assert.equal(
    credentialView(saved, null, true).explanation,
    "Your myTonies password is stored encrypted on this server.",
  );
  assert.match(credentialView(saved).explanation, PLAIN);
});


test("the session-ended state replaces the workspace and Reload reloads", () => {
  const originalDocument = globalThis.document;
  globalThis.document = {
    activeElement: null,
    createElement: (tagName) => new TinyElement(tagName),
    getElementById: () => null,
  };
  const workspace = new TinyElement("main");
  let reloads = 0;
  try {
    const button = showSessionEnded(workspace, () => { reloads += 1; });
    const text = textOf(workspace);
    assert.match(text, /Your session ended\./);
    assert.match(text, /Reload to sign in again\./);
    assert.equal(textOf(button), "Reload");
    button.listeners.get("click")();
    assert.equal(reloads, 1);
  } finally {
    globalThis.document = originalDocument;
  }
});


test("formatSize follows the server rule", () => {
  assert.equal(formatSize(0), "0 B");
  assert.equal(formatSize(5), "5 B");
  assert.equal(formatSize(2048), "2.0 KB");
  assert.equal(formatSize(10 * 1024), "10 KB");
  assert.equal(formatSize(3435973837), "3.2 GB");
  assert.equal(formatSize(21474836480), "20 GB");
});


test("Settings renders the storage row and no library path in multi-user mode", () => {
  const originalDocument = globalThis.document;
  globalThis.document = {
    activeElement: null,
    createElement: (tagName) => new TinyElement(tagName),
    getElementById: () => null,
  };
  const workspace = new TinyElement("main");
  const status = {
    build: "bd9d91b",
    credentials: { configured: false, source: "none", username: "" },
    library_dir: null,
    storage: { used_bytes: 3435973837, quota_bytes: 21474836480 },
    tonie_limit_seconds: 5400,
    usable_limit_seconds: 5370,
    tools: {},
  };
  const refresh = {
    snapshot: { status },
    subscribe: () => () => {},
    request: async () => ({ status, stale: [], errors: {} }),
  };
  try {
    createSettingsScreen({ request: async () => ({}), refresh })({
      workspace,
      signal: new AbortController().signal,
    });
    const system = descendants(workspace).find((node) => node.className === "settings-section system-settings");
    assert.match(textOf(system), /Storage3\.2 GB of 20 GB used/);
    assert.doesNotMatch(textOf(system), /Library path/);
  } finally {
    globalThis.document = originalDocument;
  }
});


test("Settings shows the build from status and no version", () => {
  const originalDocument = globalThis.document;
  globalThis.document = {
    activeElement: null,
    createElement: (tagName) => new TinyElement(tagName),
    getElementById: () => null,
  };
  const workspace = new TinyElement("main");
  const status = {
    build: "bd9d91b",
    credentials: { configured: false, source: "none", username: "" },
    tonie_limit_seconds: 5400,
    usable_limit_seconds: 5370,
    tools: {},
  };
  const refresh = {
    snapshot: { status },
    subscribe: () => () => {},
    request: async () => ({ status, stale: [], errors: {} }),
  };

  try {
    createSettingsScreen({ request: async () => ({}), refresh })({
      workspace,
      signal: new AbortController().signal,
    });
    const system = descendants(workspace).find((node) => node.className === "settings-section system-settings");
    assert.doesNotMatch(textOf(system), /Version/);
    assert.match(textOf(system), /Buildbd9d91b/);
  } finally {
    globalThis.document = originalDocument;
  }
});


test("Settings keeps service disclosures mounted while status is loading", () => {
  const originalDocument = globalThis.document;
  const document = {
    activeElement: null,
    createElement: (tagName) => new TinyElement(tagName),
    getElementById: () => null,
  };
  globalThis.document = document;
  const workspace = new TinyElement("main");
  let onRefresh;
  const refresh = {
    snapshot: { status: null },
    subscribe: (listener) => { onRefresh = listener; return () => {}; },
    request: () => new Promise(() => {}),
  };

  try {
    createSettingsScreen({ request: async () => ({}), refresh })({
      workspace,
      signal: new AbortController().signal,
    });
    const root = workspace.childNodes[0];
    const disclosure = root.childNodes.find((node) => node.className === "settings-section disclosure-settings");
    const textOf = (node) => [node?.textContent || "", ...(node?.childNodes || []).map(textOf)].join("");
    const exactDisclosure = "Service disclosuresImportant limits of the Creative Tonie connection.Private API. TonieFi uses the same private, unsupported myTonies API used by the web app. Its endpoints can change without notice.No affiliation. TonieFi is not affiliated with, endorsed by, or supported by tonies or Boxine.";
    assert.equal(textOf(disclosure), exactDisclosure);
    onRefresh({ status: null, stale: ["status"], errors: { status: new Error("offline") } });
    assert.equal(textOf(disclosure), exactDisclosure);
  } finally {
    globalThis.document = originalDocument;
  }
});


test("Replacing credentials clears a successful session test back to Configured", async () => {
  const originalDocument = globalThis.document;
  const document = {
    activeElement: null,
    createElement: (tagName) => new TinyElement(tagName),
    getElementById: () => null,
  };
  globalThis.document = document;
  const workspace = new TinyElement("main");
  const status = {
    credentials: { configured: true, source: "saved", username: "old@example.com" },
    tonie_limit_seconds: 5400,
    usable_limit_seconds: 5370,
    tools: {},
  };
  const refreshedStatus = {
    ...status,
    credentials: { configured: true, source: "saved", username: "new@example.com" },
  };
  const refresh = {
    snapshot: { status },
    subscribe: () => () => {},
    request: async () => ({ status: refreshedStatus, stale: [], errors: {} }),
  };
  const request = async (path) => path === "/api/settings/test"
    ? { email: "old@example.com" }
    : { configured: true, source: "saved", username: "new@example.com" };

  try {
    createSettingsScreen({ request, refresh })({
      workspace,
      signal: new AbortController().signal,
    });
    const nodes = descendants(workspace);
    const testConnection = nodes.find((node) => textOf(node) === "Test connection");
    await testConnection.listeners.get("click")();
    assert.match(textOf(descendants(workspace).find((node) => node.className === "account-connection-status")), /Connected/);

    const username = nodes.find((node) => node.attributes?.get("id") === "settings-username");
    const password = nodes.find((node) => node.attributes?.get("id") === "settings-password");
    const form = nodes.find((node) => node.className === "credential-form");
    username.value = "new@example.com";
    password.value = "new-password";
    await form.listeners.get("submit")({ preventDefault() {} });

    const connectionStatus = descendants(workspace).find((node) => node.className === "account-connection-status");
    assert.match(textOf(connectionStatus), /Configured/);
    assert.doesNotMatch(textOf(connectionStatus), /Connected/);
  } finally {
    globalThis.document = originalDocument;
  }
});
