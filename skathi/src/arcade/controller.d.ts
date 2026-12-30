type ApiResult = Record<string, unknown>;
export type BalanceMode = "fastest" | "services" | "rotate" | "manual";
export type SortOrder = "none" | "asc" | "desc";
export type Tab = "nodes" | "auto" | "import" | "logs" | "split";
export type Session = {
  connected: boolean;
  node_id?: string | null;
  session_id?: string;
  connected_since?: number;
};
export interface Balancer {
  mode: BalanceMode;
  enabled: boolean;
  state: "idle" | "checking" | "switching" | "ok" | "degraded";
  last_action?: string;
  search?: {id: number; stage: string; mode: BalanceMode; count: number; total: number; source: string; target?: string} | null;
  game_hold?: string;
  check_in_sec?: number;
  compare_in_sec?: number;
}
export interface ArcadeState {
  nodes: Array<ApiResult & {id: string; name: string; group: string}>;
  status: Partial<Session> & ApiResult & {balancer?: Balancer};
  subs: ApiResult[];
  settings: ApiResult;
  split_tun: ApiResult;
  country_presets: ApiResult[];
  split_presets?: ApiResult[];
  search: string;
  globalSort: SortOrder;
  groupSort: Record<string, SortOrder>;
  collapsedGroups: Set<string>;
  collapsedBeforeSearch: Set<string> | null;
  daemonUp: boolean;
  probeUp: boolean;
  initialized?: boolean;
  guardian?: {reason?: string; game?: string; ready_version?: string};
  catalog_revision?: number;
  version?: string;
  autostart?: boolean;
  is_admin?: boolean;
}

export interface HostClient {
  arcade_voice(actor: string, cue: string): Promise<boolean>;
  arcade_volume(volume: number): void;
  arcade_preferences(): Promise<Record<string, unknown>>;
  arcade_save(fighter: number, sound: boolean, linked: boolean, compact?: boolean, volume?: number, intro_seen?: boolean): Promise<unknown>;
  window_action(action: string): void;
  get_bootstrap(): Promise<ApiResult>;
  get_status(): Promise<ApiResult>;
  get_nodes(): Promise<ApiResult>;
  toggle_connect(node_id: string | null, expected?: ApiResult): Promise<ApiResult>;
  connect_node(node_id: string, expected?: ApiResult): Promise<ApiResult>;
  set_node_engine(node_id: string, engine: string): Promise<ApiResult>;
  set_node_role(node_id: string, role: string): Promise<ApiResult>;
  delete_node(node_id: string, expected: ApiResult): Promise<ApiResult>;
  probe_all(full_services: boolean, perf_check: boolean): Promise<ApiResult>;
  probe_node(id: string): Promise<ApiResult>;
  probe_group(node_ids: string[], full_services: boolean): Promise<ApiResult>;
  set_balancer_mode(mode: BalanceMode, enabled?: boolean, trigger?: boolean, expected?: ApiResult): Promise<ApiResult>;
  cancel_search(id?: number | null): Promise<ApiResult>;
  search_group(group: string, expected: ApiResult): Promise<ApiResult>;
  run_balancer(connect_if_idle: boolean, expected: ApiResult): Promise<ApiResult>;
  rename_group(old_name: string, new_name: string): Promise<ApiResult>;
  delete_group(name: string, expected: ApiResult, ids: string[]): Promise<ApiResult>;
  refresh_group(name: string, expected: ApiResult): Promise<ApiResult>;
  import_input(text: string, group: string, expected: ApiResult): Promise<ApiResult>;
  refresh_subs(expected: ApiResult): Promise<ApiResult>;
  route_check(host: string): Promise<ApiResult>;
  save_split_tun(data: ApiResult, expected?: ApiResult): Promise<ApiResult>;
  save_settings(data: ApiResult, expected?: ApiResult): Promise<ApiResult>;
  export_profile(): Promise<ApiResult>;
  import_profile(data: ApiResult, expected?: ApiResult): Promise<ApiResult>;
  set_autostart(enabled: boolean): Promise<ApiResult>;
  open_path(path: string): Promise<ApiResult>;
  is_window_hidden(): boolean;
  export_diagnostics(): Promise<ApiResult>;
  check_update(force?: boolean): Promise<ApiResult>;
  download_update(version?: string): Promise<ApiResult>;
  get_update_progress(): Promise<ApiResult>;
  apply_update(version: string, expected: ApiResult): Promise<ApiResult>;
  detect_clients(): Promise<ApiResult>;
  import_client(payload: Record<string, unknown>): Promise<ApiResult>;
  quit_for_update(): void;
  get_logs(view: string): Promise<ApiResult>;
  get_connections(): Promise<ApiResult>;
  pick_json_file(): Promise<{ ok: boolean; text: string }>;
  pick_exe_file(): Promise<{ ok: boolean; path: string; name?: string }>;
}

export function pollStatus(): Promise<void>;
export function mount(host: HostClient): Promise<ReturnType<typeof setInterval>>;
export function confirmAction(message: string, okLabel: string): Promise<boolean>;
export function sessionSnapshot(status: ApiResult): Session;
