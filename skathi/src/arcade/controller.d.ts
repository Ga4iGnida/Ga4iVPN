type ApiResult = Record<string, unknown>;

export interface HostClient {
  arcade_voice(actor: string, cue: string): Promise<boolean>;
  arcade_volume(volume: number): void;
  arcade_preferences(): Promise<Record<string, unknown>>;
  arcade_save(fighter: number, sound: boolean, linked: boolean, compact?: boolean, volume?: number, intro_seen?: boolean): Promise<unknown>;
  window_action(action: string): void;
  get_bootstrap(): Promise<ApiResult>;
  get_status(): Promise<ApiResult>;
  get_nodes(): Promise<ApiResult>;
  toggle_connect(node_id: string | null): Promise<ApiResult>;
  connect_node(node_id: string): Promise<ApiResult>;
  set_node_engine(node_id: string, engine: string): Promise<ApiResult>;
  set_node_role(node_id: string, role: string): Promise<ApiResult>;
  delete_node(node_id: string): Promise<ApiResult>;
  probe_all(full_services: boolean, perf_check: boolean): Promise<ApiResult>;
  probe_node(id: string): Promise<ApiResult>;
  probe_group(node_ids: string[], full_services: boolean): Promise<ApiResult>;
  set_balancer_mode(mode: string, enabled?: boolean, trigger?: boolean): Promise<ApiResult>;
  run_balancer(connect_if_idle?: boolean): Promise<ApiResult>;
  rename_group(old_name: string, new_name: string): Promise<ApiResult>;
  delete_group(name: string): Promise<ApiResult>;
  refresh_group(name: string): Promise<ApiResult>;
  import_input(text: string, group: string): Promise<ApiResult>;
  refresh_subs(): Promise<ApiResult>;
  route_check(host: string): Promise<ApiResult>;
  save_split_tun(data: Record<string, unknown>): Promise<ApiResult>;
  save_settings(data: Record<string, unknown>): Promise<ApiResult>;
  export_profile(): Promise<ApiResult>;
  import_profile(data: Record<string, unknown>): Promise<ApiResult>;
  set_autostart(enabled: boolean): Promise<ApiResult>;
  open_path(path: string): Promise<ApiResult>;
  is_window_hidden(): boolean;
  export_diagnostics(): Promise<ApiResult>;
  check_update(force?: boolean): Promise<ApiResult>;
  download_update(): Promise<ApiResult>;
  get_update_progress(): Promise<ApiResult>;
  apply_update(): Promise<ApiResult>;
  detect_clients(): Promise<ApiResult>;
  import_client(payload: Record<string, unknown>): Promise<ApiResult>;
  quit_for_update(): void;
  get_logs(): Promise<unknown[]>;
  get_connections(): Promise<ApiResult>;
  pick_json_file(): Promise<{ ok: boolean; text: string }>;
  pick_exe_file(): Promise<{ ok: boolean; path: string; name?: string }>;
}

export function mount(host: HostClient): Promise<ReturnType<typeof setInterval>>;
