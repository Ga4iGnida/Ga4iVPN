# Ga4iVPN ♂ Dungeon Arcade

Разделённый десктопный VPN-клиент поверх **`sing-box`** и **`xray`** с нативной оболочкой **Skathi 0.15** + **WebView2**.

## Архитектура
- `daemon.py` (`http://127.0.0.1:17777`) — фоновый контроллер ядер (`sing-box.exe` / `xray.exe`), единый TUN, Split-TUN, импорт подписок и фоновый балансер (Health + Performance Check).
- `probe_service.py` (`http://127.0.0.1:17778`) — замеры HTTP 204, jitter, скорости (256 KB), TTFB и доступности 5 сервисов (ChatGPT, Gemini, DeepSeek, YouTube, Steam) строго через физический интерфейс.
- `skathi/` (`dist/release/Ga4iVPN.exe`) — нативное окно и системный трей на **Skathi 0.15** (`appWindow`, `appTray`, `skathi:fs`) с UI `web/` внутри **WebView2 `<iframe>`**.
- `cli.py` — консольное управление (`python cli.py status|nodes|start|stop|probe|services|shutdown`).
- `launcher.py` / `start.bat` — запускает `probe_service.py` от пользователя, запрашивает права администратора только для `daemon.py` (TUN) и открывает `Ga4iVPN.exe`.
- `app.py` / `tray.py` — legacy-фолбэк на `pywebview` / `pystray` (используется только если `Ga4iVPN.exe` не собран).

## Зависимости
- **Ядра**: поместите `sing-box.exe`, `xray.exe`, `wintun.dll`, `geoip.dat`, `geosite.dat` в `./deps/` (или задайте пути в `data/settings.json`).
- **Python 3.12+**: `pip install -r requirements.txt`
- **Сборка GUI (Skathi + Bun 1.5+)**:
  ```powershell
  cd skathi
  bun install
  bun run publish
  ```
  Собранный бинарник появится в `skathi/dist/release/Ga4iVPN.exe` (`web/` синхронизируется автоматически через `sync.mjs`).

## Запуск
Запустите `start.bat` и подтвердите UAC для запуска `daemon.py` (поднятие TUN). Закрытие или сворачивание окна прячет клиент в трей и **не** отключает VPN.

> **Важно**: перед публикацией Skathi для другого пути установки обновите `C:\Ga4iVPN\data` в `skathi/sk.config.json` (`permissions.fs`) и `skathi/src/App.vue`.
