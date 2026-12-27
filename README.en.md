<p align="center"><a href="./README.md">RU · Русский</a>　│　<strong>EN · English</strong></p>

![Ga4iVPN — Dungeon Arcade](docs/images/dungeon.svg)

<p align="center"><strong>A Windows x64 VPN client powered by sing-box and Xray</strong><br>
Bring your own servers, compare latency and connect through one or two hops.</p>

<p align="center">
  <a href="https://github.com/Ga4iGnida/Ga4iVPN/releases/latest"><strong>⬇ Download for Windows x64 · ZIP</strong></a>
  &nbsp; · &nbsp; <a href="https://github.com/Ga4iGnida/Ga4iVPN/releases">All releases</a>
</p>

<p align="center"><a href="#installation">Installation</a>　·　<a href="#first-connection">First connection</a>　·　<a href="#ru-relay">RU Relay</a>　·　<a href="#kill-switch">Kill Switch</a>　·　<a href="#choose-your-fighter">Fighters</a>　·　<a href="#troubleshooting">Help</a></p>

![Dungeon Arcade with Billy, a Moscow to Helsinki route and service checks](docs/images/arcade.png)

*Ga4iVPN 2.6.0. All screenshots use sample servers and measurements. The app interface is in Russian. This guide includes the Russian labels you need.*

**You need a subscription or server credentials from your provider.** The ZIP includes Python, its libraries, sing-box, Xray, Wintun and geodata. No build tools or WebView2 installation required.

## Installation

1. Download the latest ZIP above. On the release page, look for `Ga4iVPN-*-win-x64.zip` under **Assets**. The **Source code** downloads are for developers.
2. Verify the SHA-256 checksum before running anything. Extract the entire archive to a personal folder where other users cannot modify the files.
3. **For a portable launch**, double-click `start.bat`. Approve the Windows UAC prompt for the network service. The client window opens automatically.

<details>
<summary><strong>Verify the download in PowerShell</strong></summary>

Open PowerShell in the folder containing the ZIP and run the following command.

```powershell
Get-FileHash .\Ga4iVPN-*-win-x64.zip -Algorithm SHA256
```

Compare the `Hash` field with the `.sha256` asset on the [latest release page](https://github.com/Ga4iGnida/Ga4iVPN/releases/latest), ignoring letter case. Stop if the values differ. The app has no Authenticode signature. You can verify the GitHub Actions provenance with `gh attestation verify Ga4iVPN-*-win-x64.zip --repo Ga4iGnida/Ga4iVPN --signer-workflow Ga4iGnida/Ga4iVPN/.github/workflows/release.yml`.

</details>

<details>
<summary><strong>Install in Program Files and add a Start menu shortcut</strong></summary>

For a permanent installation, you can separate application files from user data. Exit the previous version from the system tray and back up your `data` folder. Open PowerShell **as administrator** in the extracted folder containing `start.bat`.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\packaging\install.ps1
```

The [installer](packaging/install.ps1) places the app in `%ProgramFiles%\Ga4iVPN`, stores user data in `%LOCALAPPDATA%\Ga4iVPN\data` and adds **Ga4iVPN** to the Start menu. You can uninstall it from Windows Settings under Installed apps.

</details>

### Upgrading from 2.9.2

If the old updater closes without installing, exit from the tray and extract the verified new ZIP into a **separate directory**. Run **upgrade-2.9.2.bat** there (as administrator for Program Files), enter the old folder containing **start.bat** and press Enter. Approve the service prompt and wait for your server list. The old folder name may still include the previous version number.

From 2.9.3 onward use the in-app updater. It verifies SHA-256, backs up changed files and profile data under data/backups, checks the window and services and restores the previous files on installation failure. See data/logs/update.log for errors. Backups contain private settings.

## First connection

**Have a subscription URL?** Copy it and click **Вставить из буфера и подключиться** (paste and connect) on the empty server screen. The client imports the list and starts server selection.

**Prefer to choose a server yourself?** Press <kbd>Ctrl</kbd> + <kbd>I</kbd>, paste a link or configuration and click **Добавить серверы** (add servers). Open **Серверы** (servers), click **Замерить пинг** (measure latency) and select a row. The server name and connection status appear at the top.

Supported formats include HTTP(S) subscriptions, VLESS, VMess, Trojan, Shadowsocks, TUIC and Hysteria2 links, sing-box JSON and Clash YAML. Transport support depends on the core.

| Task | Where to find it |
| --- | --- |
| Find a server, change its core or assign a role | <kbd>Ctrl</kbd> + <kbd>F</kbd>, then the **•••** menu on the server row |
| Check ChatGPT, Gemini, DeepSeek, YouTube and Steam | **Чек сервисов** for the selected server |
| Refresh subscriptions or set a schedule | **Импорт → Обновить подписки**. The history lists added, removed and changed entries |
| Route apps and domains separately | **Split-TUN** supports country, domain, IP/CIDR, process and executable path rules |
| Recover after sleep or a network change | **Настройки → Автовосстановление соединения** |
| Start with Windows, connect on launch or transfer a profile | **Настройки** (settings) |
| Keep the tunnel active in the background | Close the window to hide it in the tray. Choose **Выход (выключить VPN)** in the tray to stop the services |

## Routing profiles

Open **Split-TUN → Режим маршрутизации** (routing mode). A single server is enough to get started.

| Mode | Traffic path |
| --- | --- |
| **RU Direct** | By default, Russian destinations go directly to the network. Other traffic goes through the VPN. Adjust these rules in Split-TUN. |
| **RU Exit** | Uses the selected server as a full-tunnel exit. Choose a server in Russia if you need a Russian IP address. |
| **RU Relay** | The connection goes through an intermediate **Relay** before reaching the **Exit**. The destination sees the exit address. |

### Geo databases and route checks

In **Split-TUN**, RU Direct bypasses matching destinations in exclusion mode and tunnels matches in inclusion mode. RU combines a [domain list](https://github.com/v2fly/domain-list-community/blob/master/data/category-ru) and [IP networks](https://github.com/SagerNet/sing-geoip/tree/rule-set).

The ZIP includes sing-box databases for all five presets. Background updates run weekly and retry after five minutes on failure. The last working cache remains available. Updates take effect on the next connection. If a custom list is unavailable and has no working copy, reconnect once it downloads.

Connect with sing-box TUN, enter a domain or IP under **Split-TUN** and click **Проверить**. The forecast uses system DNS and up to four addresses, excluding process rules. Browser DNS and CDN addresses may differ. Xray uses separate DAT files.

### Quick rules and IPv6

With sing-box, open **Журнал → Соединения** (Log → Connections). Choose bypass or VPN for a single host or IP. The **.exe** button applies to all processes with that name. To remove a rule, click its × in **Split-TUN** and save. For RU Relay, select custom Split-TUN.

For public destinations, exact hosts and IPs precede forced VPN domains, quick process rules, presets and regular lists, in that order. Presets keep their labeled direction in both modes. Older preset entries remain manual rules.

With IPv6 set to Off, TUN captures and blocks IPv6 and the built-in DNS returns empty AAAA replies. Auto applies this behavior only when split routing is active and the provider has no usable IPv6.

### RU Relay

![Two-hop connection from a PC through Moscow and Helsinki to the internet](docs/images/route.svg)

For this example, use **Moscow** and **Helsinki**. You need two different servers that support a common core. Confirm their locations with your provider. The `[RELAY]` and `[EXIT]` labels are manual tags and do not verify geography.

1. Import both servers. Disconnect any active VPN session before changing the route.
2. In **Split-TUN**, choose **RU Relay**. Select **Moscow** in the intermediate server field.
3. Start with **Весь трафик через RU Relay** (full tunnel) and MTU **1400**. Click **Сохранить режим** (save mode).
4. Return to **Серверы** and click **Helsinki**. This selection determines the exit. Look for `Moscow → Helsinki` and **VPN подключён** (VPN connected) at the top.

You can also route Russian destinations directly or use custom Split-TUN rules. If automatic selection is on, check the selected exit. Mark trusted exits as **[EXIT]** in the **•••** menu. If any exit is marked, RU Relay automatic selection is restricted to marked exits. Otherwise it considers compatible nodes except the selected relay and nodes marked **[RELAY]**. Verify server locations with your provider.

<details>
<summary>Show the RU Relay settings</summary>

![Relay selection, split routing modes and chain MTU](docs/images/relay.png)

</details>

> [!IMPORTANT]
> Removing the selected relay stops the chain. Windows can resume direct routing if Kill Switch is off.

## Kill Switch

This system-wide Windows feature protects a VPN session. **Off by default.**

1. Disconnect first. Enable **Настройки → Общие настройки → Kill Switch** (Settings → General → Kill Switch).
2. Connect and look for **защита активна** (protection active). Protected sessions use full tunnel. Split-TUN exceptions are suspended. Direct LAN access, other VPNs and probes of other first hops may be unavailable.
3. If the core crashes, Windows Filtering Platform blocks outbound IPv4 and IPv6 outside the tunnel, including DNS, throughout recovery. Exceptions cover loopback, DHCP and the core connecting to the first hop's address and port. The first hop hostname can use system DNS **before** filters are armed.

**Restore normal internet access** by disabling protection or quitting the VPN from the tray. If the window is unavailable, run `restore-internet.bat` from the same installation. It requests a disconnect and disables protection via the local service. Restart Windows if the daemon is frozen.

The policy does not cover boot, manual disconnect, app exit or a crash of the controller daemon itself. The initial VPN connectivity check must succeed, otherwise temporary filters are removed. Filters do not survive a reboot. Reconnect after turning protection off to restore Split-TUN.

## Choose your fighter

<kbd>F2</kbd> cycles fighters. <kbd>F3</kbd> toggles voice clips. With fighter linking on, Mark pauses automation and Billy, Van or Ricardo restore it. To keep it off across fighter changes, clear **Настройки → Фоновый балансер → Включено** in an automatic mode and save. Changing fighters alone never connects the VPN.

With automation enabled, **Подключить** runs server selection. Selecting an individual server connects to it directly. The default health check interval is 45 seconds. Billy compares eligible nodes every 300 seconds, adjustable from 60 to 3600 seconds. Lightweight HTTP 204 checks shortlist candidates before optional speed tests. Confirmed failures can trigger an earlier scan subject to the switching cooldown.

Settings show recent decisions and separate warm HTTP 204 latency, jitter, speed and average response time across reachable services. The last detailed results remain visible between lightweight checks.

| Fighter | Mode | How it works |
| --- | --- | --- |
| **Billy** | Самый быстрый · Fastest | Compares HTTP 204 latency. A healthy connection only switches for an improvement of more than 15% and at least 20 ms. |
| **Van** | По сервисам · Services | Requires every selected service to work, then compares connection quality. An empty selection means all five services. |
| **Ricardo** | По кругу · Rotate | Cycles through up to three top candidates in list order, respecting the configured cooldown. |
| **Mark** | Вручную · Manual | Pauses background selection. Pick a server from the list. |

### How Billy compares servers

Billy shortlists three alternatives and expands the group to at most six if latencies tie at third place. Lower jitter wins a tie, followed by higher historical availability. The active server joins the same round outside this limit. If no alternative qualifies, the next batch is tested.

A healthy connection switches only for a gain above 15% and at least 20 ms. For a narrow win (at most 25 ms or at most 20%), both servers must confirm the gain in another HTTP 204 round without a speed test. The decision log shows the shortlist, final measurements and outcome.

### Game mode

Open **Настройки → Фоновый балансер**, enable **Игровой режим**, review the executable names and click **Сохранить настройки**. Game mode defaults to off. Path of Exile and PoE 2 are prelisted. Add one .exe name per line without directories.

While a listed game is running and the active route answers HTTP 204, the balancer runs lightweight checks only and defers automatic switching. Normal checks resume on the next cycle after the game exits. Recovery from lost connectivity, manually switching servers or restarting the app can interrupt play.

Each optional speed test downloads 256 KB. The percentage beside the latency shows the share of successful probes over 24 hours.

<details>
<summary><strong>Compact mode without portraits or voice clips</strong></summary>

Enable **Настройки → Компактный классический вид**. The same panel lets you select the balancing mode directly.

![Compact view showing server availability statistics](docs/images/compact.png)

</details>

## Troubleshooting

- **Cannot reach the core.** Exit the previous copy from the tray. Use `start.bat` or the Start menu shortcut and approve UAC. Two copies share the same local ports.
- **The chain will not connect.** Check that the relay and exit are different, reachable and compatible with the same core. Open **Журнал** (log) for details.
- **Need to report a problem?** Select **Журнал → Экспорт диагностики** (export diagnostics). Review the ZIP before sharing. Keep your `data` folder, subscription links, keys and API token private.
- **Updating.** Open **Настройки → Проверить обновления** (check for updates). The client verifies the downloaded ZIP against its SHA-256 checksum. Exit from the tray and back up your data before replacing files.

<details>
<summary><strong>Development, builds and network testing</strong></summary>

The native Skathi interface lives in [skathi/src](skathi/src). The [daemon](daemon.py) controls the tunnel and balancer on `127.0.0.1:17777`. The [probe service](probe_service.py) runs on `127.0.0.1:17778`. The local API uses a bearer token.

Build on Windows x64 with Python 3.12+, Node.js and Bun. To run from source, copy `deps` from the release ZIP into the project root.

```powershell
python -m pip install -r requirements.txt
python -m unittest discover -s tests -v
node --test tests/arcade.test.cjs
cd skathi
bun install --frozen-lockfile
bun run typecheck
bun run check
bun run publish
cd ..
python packaging/portable.py C:\BuildCache\Ga4iVPN skathi/dist/release
```

[CI](.github/workflows/ci.yml) checks the configurations and runs both cores on loopback. Tests cover chained DNS, IPv4 and IPv6, failure of either hop and recovery without changing system routes. Live tests still need to cover core and exit switching, relay and exit outages, DNS and IPv6, Windows sleep, Wi-Fi ↔ Ethernet changes, TLS fragmentation and recovery after a failed Split-TUN change.

</details>

[MIT](LICENSE) · [sing-box](https://github.com/SagerNet/sing-box/tree/v1.14.11) · [Xray-core](https://github.com/XTLS/Xray-core/tree/v26.12.22) · [Fonts](web/fonts) · [Voice sources](web/voices/sources.json) · [CI](https://github.com/Ga4iGnida/Ga4iVPN/actions/workflows/ci.yml)
