# Ga4iVPN maintenance

Feature freeze is active until the owner requests new functionality. Keep maintenance changes to fixes, refactoring, tests and documentation. Keep explicitly requested UI changes separate from changes in VPN policy.

- Run DEV from this checkout. Keep working Portable data, ports, tunnels and firewall rules out of tests. Use an isolated GA4I_DATA_DIR and the offline Arcade fixture.
- Keep controller.js focused on mounting and polling. Import feature modules directly and keep their dependency graph acyclic.
- Supervisor owns one session, lock and core lifetime. Keep ranking in balancing.py, recovery in watchdog.py and process operations in engine_runtime.py.
- Keep HTTP authentication and response writes in daemon.py. CatalogActions owns the catalog revision and subscription refresh lock.
- When adding a Python runtime module check packaging/portable.py and core/updater.py. Exercise the package tests as well as the changed behavior.
