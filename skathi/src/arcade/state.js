// @ts-check
/** @typedef {import("./controller").ArcadeState} ArcadeState */
/** @typedef {import("./controller").Tab} Tab */
/** @type {import("./controller").HostClient} */
let host;

/** @type {ArcadeState} */
let STATE = {
  nodes: [],
  status: {},
  subs: [],
  split_tun: {},
  country_presets: [],
  settings: {},
  search: "",
  globalSort: "none", // "none" | "asc" | "desc"
  groupSort: Object.create(null),      // { [groupName]: "none" | "asc" | "desc" }
  collapsedGroups: new Set(),
  collapsedBeforeSearch: null,
  daemonUp: false,
  probeUp: false,
};

let connectionRevision = 0;

/** @type {Tab} */
let openTab = "nodes";

/** @param {Tab} tab */
function setOpenTab(tab) { openTab = tab; }
let pending = "";

let compactMode = false;
/** @param {boolean} value */
function setCompact(value) { compactMode = value; }
/**
 * @param {import("./controller").HostClient} client
 */
function setHost(client) { host = client; }
function invalidateConnection() { connectionRevision++; }
/** @param {string} text */
function setPending(text) { pending = text; }
/** @param {Partial<ArcadeState>} boot */
function mergeBootstrap(boot) { STATE = {...STATE, ...boot}; }

export {
  STATE,
  compactMode,
  connectionRevision,
  host,
  invalidateConnection,
  mergeBootstrap,
  openTab,
  pending,
  setCompact,
  setHost,
  setOpenTab,
  setPending
};
