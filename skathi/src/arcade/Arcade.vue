<template>

  <main id="hero">

    <section class="deck">
      <button id="fighter" title="Сменить бойца · F2">
        <span id="portrait"></span><span id="fighterName"></span>
      </button>
      <div class="screen">
        <div class="state drag"><span id="statusLabel" role="status">Запуск…</span><span id="currentPing"></span></div>
        <strong id="activeNodeName" class="drag">Ищем серверы…</strong>
        <div class="meta drag"><span id="activeEngineBadge"></span><span id="activeProtoBadge"></span><span id="mode"></span><span id="sessionUptime"></span><span id="balancerState"></span></div>
        <button id="dialogue" title="Показать всю реплику или повторить">
          <span id="quote"></span><span class="speechBars" aria-hidden="true"><i></i><i></i><i></i><i></i><i></i></span>
        </button>
      </div>
      <div class="rightDeck">
        <div class="windowControls">
          <button data-win="min" title="Свернуть">−</button>
          <button data-win="zoom" title="Развернуть или восстановить">□</button>
          <button data-win="tray" title="Свернуть в трей (VPN продолжит работу)">×</button>
        </div>
        <section id="servicesStrip"></section>
      </div>
    </section>
    <section class="keys">
      <button id="connectBtn" disabled><i></i><span id="actionText">Запуск</span></button>
      <button id="probeAllBtn" title="Замерить задержку всех серверов по HTTP 204">Замерить пинг</button>
      <button id="checkFiveBtn" title="Проверить пять сервисов на выбранном сервере">Проверить сервисы</button>
      <div class="vents"></div>
      <div class="sound-wrap">
        <button id="sound" title="Включить или отключить голос · F3" aria-label="Озвучка бойцов" aria-pressed="true">
          <svg viewBox="0 0 20 18" width="20" height="18" aria-hidden="true">
            <path fill="currentColor" d="M1 6h4l5-4v14l-5-4H1z"/>
            <path class="waves" d="M13 6v6M16 3v12" fill="none" stroke="currentColor" stroke-width="2"/>
            <path class="cross" d="m13 6 6 6m0-6-6 6" fill="none" stroke="currentColor" stroke-width="2"/>
          </svg><kbd>F3</kbd>
        </button>
        <div class="sound-pop" role="group" aria-label="Громкость озвучки">
          <input type="range" id="soundVolume" min="0" max="100" step="5" value="100" aria-label="Громкость озвучки" />
          <span id="soundVolLabel">100%</span>
        </div>
      </div>
      <button id="selectFighter" title="Выбрать бойца (F2)">Смена бойца <kbd>F2</kbd></button>
    </section>
    <button id="connectionAlert" class="hidden">
      <span id="connectionMessage" role="status"></span><b id="connectionAction"></b>
    </button>
    <aside id="panel">
      <div class="panel-top" hidden>
        <div id="panelTitle"></div>
        <div id="settingsNav" class="hidden" role="group" aria-label="Раздел настроек">
          <button data-settings="balanceDeck" aria-pressed="true">Балансер</button>
          <button data-settings="generalDeck" aria-pressed="false">Общие</button>
          <button data-settings="updateCard" aria-pressed="false">Обновления</button>
        </div>
        <button id="close" title="Закрыть (Esc)">×</button>
      </div>
      <section class="tab active" id="tab-nodes">
        <div class="toolbar">
          <input type="search" id="searchInput" class="input search" aria-label="Поиск сервера" placeholder="Сервер, адрес, группа или протокол   ·   Ctrl+F"/>
          <button id="expandAllBtn">Свернуть группы</button>
          <button id="sortPingBtn" title="Сортировать по задержке">↕ По пингу</button>
        </div>
        <div class="columns"><span>Сервер</span><span>Адрес</span><span>Ядро</span><span>Протокол</span><span class="speedCell">Мбит/с</span><span class="serviceCell">Сервисы</span><span>Пинг</span><span class="uptimeCell" title="Успешные проверки за 24 часа">За 24 ч</span></div>
        <div id="nodesList"></div>
        <div id="watchBar">
          <button id="watchProfile" title="Открыть настройки балансера"></button>
          <span id="watchTime"></span>
          <button id="watchGame" class="hidden"></button>
          <button id="watchUpdate" class="hidden" title="Открыть обновления"></button>
        </div>
      </section>
      <!-- TAB: IMPORT -->
      <section class="tab" id="tab-import">
        <div class="card">

          <p class="hint">
            Вставьте <b>HTTP(S)-ссылку на подписку</b>, одну или несколько ссылок
            (<code>vless://</code>, <code>vmess://</code>, <code>trojan://</code>, <code>tuic://</code>, <code>hysteria2://</code>, <code>hy2://</code>, <code>ss://</code>),
            или конфигурацию <code>sing-box</code> JSON / Clash YAML.
          </p>
          <input type="text" id="importGroup" class="input" aria-label="Название группы" placeholder="Название группы (необязательно)" />
          <textarea id="importText" class="textarea" aria-label="Ссылка на подписку, URI или конфиг" placeholder="vless://... или https://example.com/sub"></textarea>
          <div class="row">
            <button class="btn btn-gold" id="doImportBtn">Добавить серверы</button>
            <button class="btn" id="refreshSubsBtn">Обновить подписки</button>
          </div>
        </div>
        <div class="card">
          <h3>Подписки</h3>
          <div class="row">
            <label class="field-label" for="subRefreshHours">Автообновление (часов, 0 = выкл.):</label>
            <input type="number" id="subRefreshHours" class="input" style="max-width:100px" min="0" max="168" />
            <button class="btn" id="saveSubScheduleBtn">Сохранить</button>
          </div>
          <div id="subsList" class="subs-list"></div>
        </div>
        <div class="card">
          <h3>Импорт из другого клиента</h3>
          <p class="hint">Перенос подписок, серверов и прямых правил Split-TUN из <b>Hiddify</b>, <b>v2rayN</b> или <b>Clash / Mihomo</b>. Существующие правила сохраняются.</p>
          <div id="detectedClients" class="row"></div>
          <div class="row">
            <button class="btn" id="importClientFileBtn">Выбрать файл (JSON / YAML)</button>
            <button class="btn" id="detectClientsBtn">Найти установленные</button>
          </div>
        </div>
      </section>

      <!-- TAB: SPLIT-TUN -->
      <section class="tab" id="tab-split">
        <div class="card">
          <div class="row space-between">
            <h3>Режим маршрутизации</h3>
            <span class="hint" id="routingBadge">Fail-closed</span>
          </div>
          <div class="row">
            <label class="field-label" for="routingProfile">Режим:</label>
            <select id="routingProfile" class="input select" aria-label="Режим маршрутизации">
              <option value="ru_direct">RU Direct (RU напрямую, остальное через VPN)</option>
              <option value="ru_exit">RU Exit (весь трафик через выбранный RU-сервер)</option>
              <option value="ru_relay">RU Relay (Устройство → RU Relay → Foreign Exit)</option>
            </select>
          </div>
          <div id="ruRelayFields" class="hidden">
            <div class="grid-2">
              <label class="field-block">
                <span class="field-label">RU Relay (промежуточный сервер):</span>
                <select id="relayNodeSelect" class="input select" aria-label="RU Relay сервер"></select>
              </label>
              <label class="field-block">
                <span class="field-label">Маршруты внутри RU Relay:</span>
                <select id="relaySplitMode" class="input select" aria-label="Режим Split-TUN для RU Relay">
                  <option value="full_tunnel">Весь трафик через RU Relay (рекомендуется)</option>
                  <option value="ru_direct_relay">RU напрямую, остальное через RU Relay</option>
                  <option value="custom_split">Свои правила Split-TUN</option>
                </select>
              </label>
              <label class="field-block">
                <span class="field-label">MTU цепочки (1280–9000):</span>
                <input type="number" id="relayChainMtu" class="input" min="1280" max="9000" value="1400" />
              </label>
            </div>
            <p class="hint">При сбое или удалении Relay туннель останавливается (без прямого отката). RU Relay уменьшает видимость прямых зарубежных IP для оператора, но не гарантирует исключения из возможных операторских лимитов или обнаружения VPN.</p>
          </div>
          <div class="row">
            <button class="btn btn-gold" id="saveRoutingBtn">Сохранить режим</button>
          </div>
        </div>
        <div class="card">
          <div class="row space-between">
            <h2>Раздельное туннелирование</h2>
            <label class="switch">
              <input type="checkbox" id="stEnabled" checked />
              <span>Включено</span>
            </label>
          </div>

          <div class="row">
            <label class="field-label" for="stMode">Режим:</label>
            <select id="stMode" class="input select" aria-label="Режим раздельного туннелирования">
              <option value="blacklist">Исключить из VPN всё указанное</option>
              <option value="whitelist">Направить через VPN только указанное</option>
            </select>
          </div>

          <div class="field-block">
            <div class="field-label">Страны (geoip / geosite):</div>
            <div id="countryChips" class="chips"></div>
            <div class="hint" id="geoStatus" aria-live="polite"></div>
          </div>

          <div class="field-block">
            <div class="field-label">Пресеты · направление указано на кнопке, ручные правила сохраняются</div>
            <div id="splitPresetChips" class="chips"></div>
            <div id="routeOverrides" class="chips"></div>
          </div>

          <div class="field-block">
            <label for="routeHost" class="field-label">Проверка маршрута · sing-box TUN</label>
            <div class="row">
              <input id="routeHost" class="input" placeholder="music.yandex.ru" maxlength="253" spellcheck="false" />
              <button id="routeCheck" class="btn" type="button">Проверить</button>
            </div>
            <div class="hint" id="routeResult" aria-live="polite" style="white-space: pre-line; overflow-wrap: anywhere"></div>
            <div class="hint">Прогноз по активным правилам и DNS без учёта приложения. Для точной проверки адреса введите IP.</div>
          </div>

          <div class="grid-2">
            <div class="field-block">
              <label class="field-label" for="stGeosites">Свои Geosite (по одному в строку):</label>
              <textarea id="stGeosites" class="textarea sm" placeholder="telegram&#10;steam"></textarea>
            </div>
            <div class="field-block">
              <label class="field-label" for="stGeoips">Свои GeoIP:</label>
              <textarea id="stGeoips" class="textarea sm" placeholder="ru&#10;ua&#10;kz"></textarea>
            </div>
            <div class="field-block">
              <label class="field-label" for="stDomains">Домены (напр. <code>example.ru</code>, <code>ru</code>):</label>
              <textarea id="stDomains" class="textarea md"></textarea>
            </div>
            <div class="field-block">
              <label class="field-label" for="stIps">IP / CIDR:</label>
              <textarea id="stIps" class="textarea md"></textarea>
            </div>
            <div class="field-block">
              <label class="field-label" for="stProcs">Процессы (<code>BackOffice.exe</code>, <code>steam.exe</code>):</label>
              <textarea id="stProcs" class="textarea md"></textarea>
            </div>
            <div class="field-block">
              <label class="field-label" for="stProcPaths">Пути к .exe:</label>
              <textarea id="stProcPaths" class="textarea md"></textarea>
              <button class="btn sm" id="pickExeBtn">+ Выбрать .exe</button>
            </div>
          </div>

          <div class="field-block">
            <label class="field-label" for="stOverride">Через VPN · ниже приоритета точных правил соединений</label>
            <textarea id="stOverride" class="textarea sm" placeholder="chatgpt.com"></textarea>
          </div>

          <div class="row">
            <button class="btn btn-gold" id="saveSplitBtn">Сохранить Split-TUN</button>
            <span class="hint" id="splitSaveHint" role="status"></span>
          </div>
        </div>
        <div class="card">
          <div class="row space-between">
            <h3>DPI Toolkit (TLS Fragment)</h3>
            <label class="switch">
              <input type="checkbox" id="dpiEnabled" />
              <span>Включено</span>
            </label>
          </div>
          <p class="hint">Опциональная фрагментация TLS ClientHello для обхода DPI: в <code>sing-box</code> включается <code>tls.fragment</code>, а параметры <b>Packets / Length / Interval</b> применяются к <code>Xray</code> (<code>freedom.fragment</code>). При сохранении активное подключение перезапустится.</p>
          <div class="grid-2">
            <label class="field-block">
              <span class="field-label">Packets (<code>tlshello</code> или <code>1-3</code>):</span>
              <input type="text" id="dpiPackets" class="input" placeholder="tlshello" />
            </label>
            <label class="field-block">
              <span class="field-label">Length (байт, напр. <code>100-200</code>):</span>
              <input type="text" id="dpiLength" class="input" placeholder="100-200" />
            </label>
            <label class="field-block">
              <span class="field-label">Interval (мс, напр. <code>10-20</code>):</span>
              <input type="text" id="dpiInterval" class="input" placeholder="10-20" />
            </label>
          </div>
          <div class="row">
            <button class="btn" id="saveDpiBtn">Сохранить DPI-профиль</button>
          </div>
        </div>
      </section>

      <!-- TAB: AUTO-SWITCH -->
      <section class="tab" id="tab-auto">
        <div class="card" id="balanceDeck">
          <div class="balanceBar">
            <div class="row balanceHead">
              <h2>Фоновый балансер</h2>
              <label id="autoSwitch" class="switch" title="Применяется сразу">
                <input type="checkbox" id="asEnabled" aria-label="Фоновый балансер" />
                <b id="autoCaption">Выкл</b>
              </label>
              <span id="autoNotice" role="status"></span>
              <span class="hidden" id="autoDraft" role="status"></span>
              <div class="row balanceActions">
                <button class="btn hidden" id="revertAutoBtn" title="Отменить правки параметров балансера">Отменить</button>
                <button class="btn btn-gold" id="saveAutoBtn" aria-keyshortcuts="Control+S">Сохранить <span>параметры</span><kbd>Ctrl+S</kbd></button>
                <button class="btn" id="runBalancerBtn">Проверить сейчас</button>
              </div>
            </div>
            <div id="autoDraftMessage" role="alert"></div>
          </div>
          <div class="balanceReadout">
            <div class="row">
              <strong id="autoProfile"></strong>
              <span id="connectionSource"></span>
              <span>Проверка <b id="checkClock">—</b></span>
              <span>Сравнение <b id="compareClock">—</b></span>
            </div>
            <div id="balancerMetrics"></div>
          </div>
          <div class="balanceColumns">
            <div class="balanceSetup">
              <div class="row">
                <label for="asMode">Режим</label>
                <select id="asMode" class="input select">
                  <option value="fastest">Самый быстрый</option>
                  <option value="services">По сервисам</option>
                  <option value="rotate">По кругу</option>
                  <option value="manual">Вручную</option>
                </select>
              </div>
              <label class="switch"><input type="checkbox" id="linkProfile" checked /> Менять режим вместе с бойцом</label>
              <div class="balanceOptions">
                <div class="tuneGrid">
                <label class="tune">Проверка, с<input type="number" id="asInterval" class="input" min="15" max="600" /></label>
                <label class="tune">Поиск Билли, с<input type="number" id="asCompareInterval" class="input" min="60" max="3600" /></label>
                <label class="tune">Макс. пинг, мс<input type="number" id="asMaxPing" class="input" min="80" max="5000" /></label>
                <label class="tune">Макс. джиттер, мс<input type="number" id="asMaxJitter" class="input" min="20" max="2000" /></label>
                <label class="tune">Ошибок подряд<input type="number" id="asFailCount" class="input" min="1" max="10" /></label>
                <label class="tune">Пауза после смены, с<input type="number" id="asCooldown" class="input" min="0" max="1800" /></label>
                <label class="tune">Мин. скорость, Мбит/с<input type="number" id="asMinSpeed" class="input" min="0" max="1000" step="0.1" /></label>
                </div>
                <label class="switch"><input type="checkbox" id="asPerfCheck" checked /> Тест скорости и времени ответа · 256 КБ</label>
                <label class="switch"><input type="checkbox" id="asCrossEngine" /> Переключаться между sing-box и Xray</label>
                <div class="field-block" id="requiredServices">
                  <div class="field-label">Обязательные сервисы для Вана · пустой выбор означает все пять</div>
                  <div id="reqSvcChips" class="chips"></div>
                </div>
              </div>
            </div>
            <div class="balanceSide">
              <div id="guardianStatus" class="hidden" role="status"></div>
              <div class="balanceOptions">
                <label class="switch"><input type="checkbox" id="asGameMode" /> Игровой режим</label>
                <div class="hint" id="gameStatus"></div>
                <label class="field-block" id="gameList">
                  <span class="field-label">Игры · одно имя .exe на строку</span>
                  <textarea id="asGames" class="textarea sm" spellcheck="false" placeholder="PathOfExile.exe"></textarea>
                </label>
              </div>
              <div class="field-block">
                <h3>Решения балансера</h3>
                <div id="balancerHistory" class="bal-history"></div>
              </div>
            </div>
          </div>
        </div>
        <div class="card hidden" id="generalDeck">
          <h3>Общие настройки</h3>
          <label class="switch"><input type="checkbox" id="compactMode" /> Компактный классический вид (без аркадной темы и озвучки)</label>
          <label class="switch"><input type="checkbox" id="killSwitch" /> Kill Switch · весь трафик через VPN, без Split-TUN <span id="killState"></span></label>
          <label class="switch"><input type="checkbox" id="asRecovery" checked /> Автовосстановление соединения (после краша ядра, сна и смены сети)</label>
          <label class="switch"><input type="checkbox" id="asAutostart" /> Автозапуск с Windows (свёрнутым в трей, без UAC через Планировщик)</label>
          <label class="switch"><input type="checkbox" id="asAutoConnect" /> Подключаться автоматически при запуске приложения</label>
          <div class="row">
            <label class="field-label" for="ipv6Mode">IPv6 в TUN:</label>
            <select id="ipv6Mode" class="input select" aria-label="IPv6 в TUN">
              <option value="auto">Авто (блокировать IPv6 в Split-TUN без IPv6 у провайдера)</option>
              <option value="off">Выкл (перехватывать и блокировать IPv6 в TUN)</option>
              <option value="on">Вкл (dual-stack TUN, без AAAA на direct без IPv6)</option>
            </select>
          </div>
          <div class="row">
            <button class="btn" id="exportProfileBtn">Экспорт профиля</button>
            <button class="btn" id="importProfileBtn">Импорт профиля</button>
          </div>
        </div>
        <div class="card hidden" id="updateCard">
          <h3>Обновление Ga4iVPN</h3>
          <div class="kv"><span>Установлена</span><code id="appVersion">—</code></div>
          <div class="kv"><span>Обновление</span><code id="updateStatus">Не проверялось</code></div>
          <div id="packageStatus" class="hidden" role="status"></div>
          <div id="updateProgress" class="hidden" role="progressbar" aria-label="Загрузка обновления" aria-valuemin="0" aria-valuemax="100">
            <div class="probe-progress-top"><span id="updateProgressText">Подготовка…</span><span id="updateProgressPct">0%</span></div>
            <div class="probe-track"><div id="updateProgressBar" class="update-fill"></div></div>
          </div>
          <div class="row">
            <button class="btn" id="checkUpdateBtn">Проверить обновления</button>
            <button class="btn hidden" id="downloadOnlyBtn" title="Скачать проверенный архив и оставить VPN включённым">Скачать без установки</button>
            <button class="btn btn-gold hidden" id="downloadUpdateBtn">Обновить и перезапустить</button>
            <button class="btn hidden" id="copyUpdateUrlBtn">Скопировать ссылку</button>
          </div>
          <div id="updateHint" class="hidden">Скачивание не прерывает соединение. Установка перезапустит клиент и отключит VPN.</div>
          <h3 class="serviceHeading">Службы и ядра</h3>
          <div class="kv"><span>daemon API:</span><code id="daemonApiUrl">http://127.0.0.1:17777</code></div>
          <div class="kv"><span>probe API:</span><code id="probeApiUrl">http://127.0.0.1:17778</code></div>
          <div class="kv"><span>sing-box:</span><code id="pathSb"></code></div>
          <div class="kv"><span>xray:</span><code id="pathXr"></code></div>
          <div class="kv"><span>TUN адаптер:</span><code id="pathTun"></code></div>
        </div>
      </section>

      <!-- TAB: LOGS -->
      <section class="tab" id="tab-logs">
        <div class="card">
          <div class="row space-between">
            <div class="row">
              <button class="chip active" data-journal="events" aria-pressed="true">События</button>
              <button class="chip" data-journal="balancer" aria-pressed="false">Балансер</button>
              <button class="chip" data-journal="updates" aria-pressed="false">Обновления</button>
              <button class="chip" data-journal="conns" aria-pressed="false">Соединения</button>
            </div>
            <div class="row" id="eventsActions">
              <button class="btn" id="exportDiagBtn">Экспорт диагностики</button>
              <button class="btn" id="refreshLogsBtn">Обновить</button>
            </div>
            <div class="row hidden" id="connsActions">
              <button class="btn" id="connsPauseBtn">Пауза</button>
              <button class="btn" id="refreshConnsBtn">Обновить</button>
            </div>
          </div>
          <div id="eventsPane">
            <div class="row journal-tools">
              <input type="search" class="input" id="logsSearch" aria-label="Поиск по журналу"
                     placeholder="Поиск по журналу     Ctrl+F" />
              <span class="hint" id="logsCount"></span>
              <label class="switch" title="Прокрутите вверх, чтобы приостановить обновление на время чтения">
                <input type="checkbox" id="logsFollow" checked />Автообновление
              </label>
            </div>
            <pre id="logsBox" class="logs-box" tabindex="0" aria-label="Записи журнала"></pre>
            <div class="systems"><span id="daemonBadge"></span><span id="probeBadge"></span><span id="adminBadge"></span></div>
          </div>
          <div id="connsPane" class="hidden">
            <div class="row space-between conn-bar">
              <div class="row">
                <input type="search" id="connsSearch" class="input sm" placeholder="Процесс, домен или IP…" />
                <button class="chip active" data-conn-filter="all">Все</button>
                <button class="chip" data-conn-filter="proxy">VPN</button>
                <button class="chip" data-conn-filter="direct">DIRECT</button>
              </div>
              <span class="hint" id="connsStats">—</span>
            </div>
            <div id="connsList" class="conns-list"></div>
          </div>
        </div>
      </section>
    </aside>
    <footer><button id="home">♂ GA4iVPN</button><nav>
        <button data-open="nodes">Серверы</button>
        <button data-open="import" title="Импорт (Ctrl+I)">Импорт</button>
        <button data-open="split">Split-TUN</button>
        <button data-open="auto">Настройки</button>
        <button data-open="logs">Журнал</button>
      </nav><span id="statusCount">Серверов <b id="count"></b></span><button id="updateBadge" title="Проверить обновления">v—</button><button data-open="logs" id="liveState"></button><button id="resize" title="Изменить размер">◢</button></footer>
  </main>
      <!-- Toast -->
      <div role="status" id="toast" class="toast hidden"><span id="toastText"></span><button id="toastAction" class="btn sm hidden"></button></div>

      <!-- Ping Progress Bar -->
      <div id="probeProgress" class="probe-progress hidden">
        <div class="probe-progress-top">
          <span id="probeProgressText">Пингую…</span>
          <span id="probeProgressTime">0.0 с</span>
        </div>
        <div class="probe-track">
          <div class="probe-bar"></div>
        </div>
      </div>

  <!-- Group Context Menu (RMB) -->
  <div id="groupCtxMenu" class="ctx-menu hidden" role="menu"></div>

  <!-- Rename Group Modal -->
  <div id="renameModal" class="modal-backdrop hidden" role="dialog" aria-modal="true" aria-label="Редактировать группу">
    <div class="modal-box">
      <h3>Редактировать группу</h3>
      <input type="text" id="renameInput" class="input" aria-label="Новое название группы" placeholder="Новое название группы" />
      <div class="row space-between">
        <button class="btn" id="renameCancelBtn">Отмена</button>
        <button class="btn btn-gold" id="renameSaveBtn">Сохранить</button>
      </div>
    </div>
  </div>

  <!-- Confirm Action Modal -->
  <div id="confirmModal" class="modal-backdrop hidden" role="dialog" aria-modal="true" aria-label="Подтверждение" aria-describedby="confirmMessage">
    <div class="modal-box">
      <h3 id="confirmTitle">Подтвердите действие</h3>
      <p id="confirmMessage" class="hint"></p>
      <div class="row space-between">
        <button class="btn" id="confirmCancelBtn">Отмена</button>
        <button class="btn btn-danger" id="confirmOkBtn">Удалить</button>
      </div>
    </div>
  </div>

  <!-- Intro / Fighter Guide Modal -->
  <div id="introModal" class="modal-backdrop hidden" role="dialog" aria-modal="true" aria-label="Как работают бойцы">
    <div class="modal-box intro-box">
      <h3>Бойцы и режимы Ga4iVPN</h3>
      <p class="hint">Выбор бойца (<kbd>F2</kbd> или клик по портрету) задаёт режим выбора сервера:</p>
      <ul class="intro-list">
        <li><span class="intro-pic" style="background-position:0% center"></span><div><b>BILLY · Самый быстрый</b><small>Минимальный пинг (смена при выигрыше &gt;15% и ≥20 мс).</small></div></li>
        <li><span class="intro-pic" style="background-position:33.333% center"></span><div><b>VAN · По сервисам</b><small>Проверяет отмеченные сервисы, затем выбирает лучший Score.</small></div></li>
        <li><span class="intro-pic" style="background-position:66.666% center"></span><div><b>RICARDO · По кругу</b><small>Ротация топ-3 здоровых серверов в порядке списка.</small></div></li>
        <li><span class="intro-pic" style="background-position:100% center"></span><div><b>MARK · Вручную</b><small>Выключает балансер и автопереключение — выбираешь сервер сам.</small></div></li>
      </ul>
      <p class="hint"><kbd>F3</kbd> — звук, наведение на иконку — громкость. ПКМ по серверу или группе — меню действий. Kill Switch и Split-TUN настраиваются в своих вкладках.</p>
      <div class="row space-between">
        <label class="switch"><input type="checkbox" id="introSkipCheck" /> Больше не показывать</label>
        <button class="btn btn-gold" id="introOkBtn">Понятно</button>
      </div>
    </div>
  </div>

  </template>
<style>@font-face{font-family:Arcade;src:url(../../web/fonts/pressstart2p-PressStart2P-Regular.ttf)}
@font-face{font-family:Russo;src:url(../../web/fonts/russoone-RussoOne-Regular.ttf)}
:root{
 color-scheme:dark;--shell:#373a40;--face:#484c54;--border:#40444a;--screen:#141719;
 --white:#f5f0df;--blue:#ffbf59;--muted:#a8acb1;--red:#ff7967;--green:#99dca1;
 color:var(--white);background:var(--shell);font:14px "Segoe UI",sans-serif;user-select:none
}
*{margin:0;padding:0;box-sizing:border-box;scrollbar-color:#60646a #22252a;scrollbar-width:thin}
[hidden],.hidden{display:none!important}
button,input,select,textarea{font:inherit;color:inherit}
button{border:none;background:none;cursor:pointer}
button:disabled{opacity:.55;cursor:default}
:focus-visible{outline:2px solid #ffe2a6;outline-offset:-2px}
#hero{display:flex;flex-direction:column;height:100vh;overflow:hidden;padding:0 8px}
footer,nav,.keys,.row,.toolbar,.panel-top,.systems,.group-header,.state,.meta,.row-title,.row-ping,.row-actions,.service{display:flex;align-items:center}
#home{font:italic 17px Russo;letter-spacing:-.9px;padding-right:3px;white-space:nowrap;color:#f8f2de;text-shadow:2px 2px #15181b}
.vents{flex:1;height:14px;background:repeating-linear-gradient(#181a1d 0 2px,#555960 2px 3px,transparent 3px 5px)}
nav{gap:4px}
nav button,.toolbar button,.keys button,.btn,.chip,#close{
 font-weight:600;font-size:13px;
 background:var(--face);box-shadow:inset 1px 1px #74787e,inset -1px -1px #34373d,0 1px #101114;
 border:1px solid #1b1d20;border-radius:3px;padding:5px 13px
}
nav button:hover,.toolbar button:hover,.keys button:hover,.btn:hover,.chip:hover,#close:hover{background:#595e65}
nav button[aria-expanded=true],.toolbar .active,.chip.active,button:active:not(:disabled){background:#26282d;color:var(--blue);box-shadow:inset 1px 2px #151719}
.deck,#panel{border:2px solid;border-color:#141619 #65686c #65686c #141619;background:var(--screen)}
.deck{
 display:grid;grid-template-columns:var(--size) minmax(0,1fr) clamp(186px,24vw,300px);
 --size:clamp(112px,20vh,136px);height:var(--size);margin:0 -8px;flex:none
}
#fighter{position:relative;overflow:hidden;background:#13161b;border-right:2px solid #080a0b}
#portrait{display:block;width:100%;height:100%;background:url(../../web/fighters.png) 0 center/400% 100% no-repeat;image-rendering:pixelated;filter:grayscale(.19)}
#fighterName{position:absolute;bottom:0;left:0;right:0;font:10px/20px Arcade;background:#101115;color:#ffc15c}
#fighter:hover #fighterName{background:var(--blue);color:#141619}
.screen{padding:0 2vw;display:flex;flex-direction:column;justify-content:center;min-width:0;gap:clamp(6px,1.3vh,12px)}
.state{justify-content:space-between;font:13px Russo;color:var(--muted)}
#statusLabel:before,.service:before,#liveState:before{content:"";display:inline-block;width:8px;height:8px;background:#777b80;margin-right:9px}
.connected #statusLabel,.ok span,.ping-good{color:var(--green)}
.connected #statusLabel:before,.service.ok:before,#liveState.ready:before{background:var(--green)}
.busy #statusLabel:before{background:var(--blue)}
#currentPing{color:#f7ecd0;font:15px Consolas}
#hero:not(.connected) #currentPing{font-size:13px;color:var(--muted)}
#hero:not(.connected) #servicesStrip .service span{color:var(--muted)}
#hero:not(.connected) #servicesStrip .service:before{background:#777b80}
#activeNodeName{font:clamp(21px,3vw,34px)/1.1 Russo;letter-spacing:.1px}
#activeNodeName,.row-name,.row-addr,.protocol,.toggle-group,#quote,.meta span,.engine{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.meta{gap:14px;color:#b9c0c6;font:13px Consolas}
.meta span+span:not(:empty):before{content:"/";color:#6f7479;margin-right:14px}
#quote{font:clamp(9px,1.05vw,12px)/1.6 Arcade;color:var(--blue);margin-top:2px}
#quote:before{content:"> ";color:#f48842}
#servicesStrip{align-self:center;border-left:1px dashed #55585b;padding:0 1.8vw;display:grid;gap:clamp(2px,.55vh,6px)}
.service{font:13px/1.26 Consolas;gap:0}
.service:before{height:6px;width:6px}
.service b{font-weight:normal}
.service span{margin-left:auto}
.service:not(.ok):not(.bad) span{color:var(--muted)}
.service.bad:before{background:var(--red)}
.bad span,.ping-bad{color:var(--red)}
.keys{gap:6px;min-height:53px;flex:none}
.keys button,.btn-gold{height:33px;display:inline-flex;align-items:center;justify-content:center;gap:8px;white-space:nowrap;font:13px Russo;padding:0 14px;box-shadow:inset 1px 1px #858991,inset -1px -2px #30333a,0 2px #131619}
.keys button:active{transform:translateY(1px)}
#connectBtn,.btn-gold{color:#231c16;background:#ffbc54;box-shadow:inset 1px 1px #ffe4a8,inset -1px -3px #be7326,0 2px #16191c;min-width:147px}
#connectBtn:hover,.btn-gold:hover{background:#ffd082}
.connected #connectBtn{background:#ef735a;box-shadow:inset 1px 1px #ffae83,inset -1px -3px #a94234,0 2px #16191c}
.connected #connectBtn:hover{background:#ff947a}
#connectBtn i{border-left:10px solid;border-block:6px solid transparent}
.connected #connectBtn i{border:0;width:10px;height:10px;background:currentColor}
.keys .vents{margin:0 5px}
kbd{font:11px Consolas;background:#292c31;color:#f4cd87;padding:1px 4px}
#panel{min-height:0;flex:1;display:flex;flex-direction:column;overflow:hidden}
.panel-top,.group-header,.space-between,.state{justify-content:space-between}
.panel-top{padding:6px 12px;background:#26292e;font:16px Russo}
#close{font:18px/1 Arial;padding:2px 8px}
.tab{display:none;min-height:0;padding:16px;gap:16px;overflow:auto;flex-direction:column}
.tab.active{display:flex}
#tab-nodes{gap:0;overflow:hidden;padding:0;flex:1}
.toolbar{background:#292c30;gap:6px;padding:6px 8px}
.toolbar button{flex:none;padding:4px 11px;font-size:12px}
.toolbar .search{padding:4px 9px;font-size:13px}
.columns,.happ-row{
 display:grid;align-items:center;gap:10px;
 grid-template-columns:minmax(0,1.3fr) minmax(0,1fr) 75px minmax(82px,.6fr) 62px 66px 122px 52px 60px;
 padding:0 10px
}
.columns{background:#393d43;color:#c9ccd0;min-height:24px;font:12px "Segoe UI";border-top:1px solid #565a60;border-bottom:1px solid #111317}
.columns span:first-child{padding-left:22px}
#nodesList{overflow:auto;min-height:0;flex:1}
#nodesList .card{padding:20px}
.happ-group{border-bottom:1px solid #383b42}
.group-header{padding:0 10px;cursor:pointer;background:#23262a;min-height:26px}
.toggle-group{font:bold 13px Consolas;color:#e3c18c;padding:5px 0}
.cnt{margin-left:9px;color:#a6a8aa;font-weight:400}
.more,.row-actions button{width:30px;font:13px/23px Consolas;color:inherit}
.row-actions button:first-child{font-size:17px}
.more:hover,.row-actions button:hover{background:#ffffff20}
.collapsed .group-rows{display:none}
.happ-row{height:clamp(27px,4.35vh,36px);font-size:13px;cursor:pointer;color:#babfc6}
.happ-row:nth-child(even){background:#1a1d20}
.happ-row:hover,.group-header:hover{background:#31353b}
.happ-row.selected{background:#342c20;color:#ffe1a3;box-shadow:inset 4px 0 var(--blue)}
.happ-row.selected:hover{background:#403423}
.happ-row.selected .dot,.selected .row-name{color:var(--blue)}
.happ-row.selected .row-ping{color:var(--white)}
.row-title{min-width:0}
.row-name{font-weight:600;color:#f0f0ec}
.selected small{color:inherit}
.dot{width:22px;flex:none;font-size:11px;text-align:center}
.row-addr,.protocol,.engine,.row-ping{font:13px Consolas}
small{font-size:12px;color:#90959d}
.row-ping{justify-content:space-between}
.meter{display:inline-block;width:54px;height:10px;background:#71767d42;position:relative;mask:repeating-linear-gradient(90deg,black 0 4px,transparent 4px 6px)}
.meter:before{content:"";position:absolute;inset:0 auto 0 0;width:calc(var(--bars)*6px);background:currentColor}
.ping-mid{color:var(--blue)}
footer{height:40px;flex:none;font-size:12px;color:#d3d5d9;gap:12px}
#count{color:#ffcb78;font-family:Consolas}
#updateBadge{font:12px Consolas;color:var(--muted);padding:2px 6px;border-radius:3px;margin-left:auto}
#updateBadge:hover{background:#ffffff14;color:var(--white)}
#updateBadge.available{color:#231c16;background:var(--blue);font-weight:700}
#liveState{margin-left:4px;font-size:12px}
#liveState:before{width:6px;height:6px;background:#fdaa53}
#connectionAlert{display:flex;align-items:center;gap:14px;min-height:32px;flex:none;margin-bottom:7px;padding:4px 11px;background:#28231d;border-left:3px solid var(--blue);text-align:left;font-size:13px}
#connectionAlert:hover{background:#373026}
#connectionMessage{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#connectionAction{flex:none;color:var(--blue)}
.row{display:flex;align-items:center}

.input,.textarea,.logs-box{padding:8px 10px;border:1px solid #4d5054;border-radius:2px;background:#101214;width:100%;min-width:0;user-select:text}
.input::placeholder,.textarea::placeholder{color:#9ba0a7}
.textarea{min-height:110px;font:13px Consolas,monospace}
.sm{min-height:60px}.btn.sm{min-height:0}
.md{min-height:86px}
.select{width:auto;flex:1}
.row,.chips,.systems{flex-wrap:wrap;gap:8px}
.chips{display:flex}
.card,.field-block,.subs-list,.modal-box{display:flex;flex-direction:column;gap:13px}
.field-block{min-width:0;gap:6px}
.card+.card{border-top:1px solid var(--border);padding-top:18px}
.card h2{font-size:18px}
.card h3{font-size:16px}
.hint,.field-label,.kv,.systems{color:#c4c6ca;font-size:13px;line-height:1.55}
.grid-2{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px}
.switch{display:flex;align-items:center;gap:8px;cursor:pointer}
.switch input{accent-color:var(--blue);width:18px;height:18px}
.sub-entry{border-top:1px solid var(--border);padding:10px 0;overflow-wrap:anywhere}
.sub-meta{display:flex;align-items:center;gap:14px}
.sub-meta b{font:600 15px "Segoe UI"}
.sub-history-toggle{margin-left:auto;color:var(--blue);font:600 13px "Segoe UI";padding:4px}
.sub-history-toggle:hover{text-decoration:underline}
.sub-history{padding-left:12px;border-left:2px solid var(--blue);margin-top:8px}
.sub-error{color:#ffa98d;font-size:13px}
.kv{overflow-wrap:anywhere;display:flex;gap:10px;justify-content:space-between}
.kv code,.hint code{user-select:text;color:#ebc797}
.kv code{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:75%;text-align:right}
.update-fill{height:100%;width:0%;background:var(--blue);transition:width .15s linear}
#tab-logs,#tab-logs .card,#eventsPane{min-height:0;flex:1}
#eventsPane{display:flex;flex-direction:column;gap:10px}
.journal-tools .input{flex:1;padding:5px 9px}
.journal-tools .switch{font-size:13px}
#logsCount{font:12px Consolas,monospace;margin:0 6px}
.logs-box{white-space:pre-wrap;overflow-wrap:anywhere;font:13px/1.5 Consolas,monospace;flex:1;min-height:100px;margin:0;overflow:auto}
.toast,.probe-progress,.ctx-menu,.modal-box{background:#303337;border:1px solid #696e73;box-shadow:0 12px 45px #0009;border-radius:3px}
.toast,.probe-progress{position:fixed;bottom:calc(13vh + 8px);left:50%;transform:translateX(-50%);z-index:20;padding:14px 18px;max-width:65vw;overflow-wrap:anywhere;user-select:text}
.toast{display:flex;align-items:center;gap:12px}
.toast.err{color:#ffb4be}
.btn-danger{color:#fff;background:#b83e32;box-shadow:inset 1px 1px #e2786a,inset -1px -2px #7a2119,0 2px #131619}
.btn-danger:hover{background:#d44d3f}
.onboard{align-items:flex-start;max-width:560px;margin:24px auto;padding:24px!important;border:1px solid var(--border);background:#1b1e23;border-radius:4px}
.probe-progress{width:55vw}
.probe-progress-top{display:flex;justify-content:space-between}
.probe-track{height:3px;overflow:hidden;background:#151719;margin-top:8px}
.probe-bar{height:100%;width:40%;background:var(--blue);animation:slide 1.5s ease infinite alternate}
@keyframes slide{to{transform:translateX(150%)}}
.ctx-menu{position:fixed;min-width:230px;max-width:320px;z-index:30;padding:6px}
.ctx-title,.ctx-item{display:block;width:100%;padding:8px 10px;text-align:left;border-radius:2px;overflow-wrap:anywhere}
.ctx-item:hover{background:#ffffff14}
.ctx-title{font-weight:600;color:var(--blue)}
.ctx-item.danger{color:var(--red)}
.ctx-sep{height:1px;background:#ffffff20;margin:4px}
.modal-backdrop{position:fixed;inset:0;display:grid;place-items:center;z-index:40;background:#050517ae}
.modal-box{padding:20px;width:min(400px,90vw)}
#confirmModal{z-index:45}
.intro-box{width:min(520px,92vw);display:flex;flex-direction:column;gap:12px}
.intro-list{list-style:none;display:flex;flex-direction:column;gap:8px}
.intro-list li{display:flex;align-items:center;gap:10px;background:#23262b;border:1px solid #454950;border-radius:3px;padding:6px 8px}
.intro-pic{width:40px;height:40px;flex:none;border-radius:2px;background:url(../../web/fighters.png) 0 center/400% 100% no-repeat;image-rendering:pixelated}
.intro-list b{display:block;font:13px Russo;color:var(--blue)}
.intro-list small{color:#c4c6ca;font-size:12px}

@media(max-width:890px){
 nav button{padding-inline:9px}
 #hero{padding-inline:8px}
 .keys button{padding-inline:9px;font-size:12px}
 #connectBtn{min-width:123px}
 .keys .vents{margin:0}
 .keys{gap:4px}
 .meter{width:36px;mask:repeating-linear-gradient(90deg,black 0 3px,transparent 3px 4px)}
 .meter:before{width:calc(var(--bars)*4px)}
 .protocol small{display:none}
 .screen{padding:0 14px}
 .service{font-size:12px}
 .service:before{margin-right:5px}
 .row-addr,.protocol,.engine,.row-ping{font-size:12px}
}
@media(max-height:560px){
 .keys{min-height:45px}
 .keys button{height:30px}
 .screen{gap:5px}
 .service{font-size:12px}
 footer{height:35px}
 footer nav button{padding-block:4px}
}
@media(prefers-reduced-motion:reduce){*{animation:none!important;transition:none!important}}
#dialogue{display:flex;align-items:center;text-align:left;gap:6px;min-width:0;height:20px}
#dialogue #quote{margin:0;line-height:18px}
#dialogue:hover #quote{color:#ffdc99}
#quote:after{content:"";display:inline-block;width:6px;height:7px;margin-left:6px;background:currentColor;clip-path:polygon(0 0,100% 0,50% 100%);animation:cursor 1.2s steps(2) 3}
.typing #quote:after{clip-path:none;animation:cursor .32s steps(2) infinite}
.speechBars{margin-left:auto;display:flex;gap:2px;align-items:center;height:16px;flex:none}
.speechBars i{width:3px;height:3px;background:#565950}
.speaking .speechBars i{background:var(--blue);animation:voice .42s steps(4) infinite alternate}
.speaking .speechBars i:nth-child(2){animation-delay:-.22s;animation-duration:.31s}
.speaking .speechBars i:nth-child(3){animation-delay:-.34s;animation-duration:.25s}
.speaking .speechBars i:nth-child(4){animation-delay:-.12s;animation-duration:.4s}
.speaking .speechBars i:nth-child(5){animation-delay:-.28s;animation-duration:.32s}
@keyframes voice{0%{height:3px}50%{height:14px}100%{height:6px}}
@keyframes cursor{50%{opacity:0}}
.sound-wrap{position:relative;display:inline-flex;align-items:center}
#sound{color:var(--blue);padding-inline:10px}
#sound[aria-pressed=false]{color:#e8e4de}
#sound[aria-pressed=true] .cross,#sound[aria-pressed=false] .waves{display:none}
.sound-pop{position:absolute;right:0;top:100%;z-index:25;display:none;align-items:center;gap:8px;padding:8px 10px;border-top:6px solid transparent;background:#303337;background-clip:padding-box;border-radius:3px;box-shadow:0 8px 24px #000a}
.sound-wrap:hover .sound-pop,.sound-wrap:focus-within .sound-pop{display:flex}
#soundVolume{width:104px;accent-color:var(--blue);cursor:pointer}
#soundVolLabel{font:11px Consolas;min-width:34px;text-align:right;color:var(--white)}
@media(max-width:930px){
 .keys button{padding-inline:8px;font-size:12px}
 #sound{padding-inline:7px}
 #connectBtn{min-width:124px}
 .keys kbd{display:none}
 .keys{gap:4px}
 .keys .vents{margin:0}
 .speechBars{display:none}
}
@media(max-width:790px){.keys button{padding-inline:6px;font-size:11.5px}}
@media(prefers-reduced-motion:reduce){.speaking .speechBars i{height:7px}}

.drag{cursor:move}
.windowControls{display:flex;justify-content:flex-end;height:25px}
.windowControls button{width:37px;font:18px/1 Arial;color:#ddd}
.windowControls button:hover{background:#44484a}
.windowControls button:last-child:hover{background:#ad4035}
#servicesStrip{gap:0;height:calc(var(--size) - 30px)}
#servicesStrip .service{font-size:12px}
#balancerState{color:#99dca1}
#resize{cursor:nwse-resize;color:#919498}
@media(max-width:870px){footer{gap:6px}footer nav button{padding-inline:7px}footer #home{font-size:14px}#statusCount{display:none}}
#hero.compact{--shell:#1d2025;--face:#2b3038;--border:#343942;--screen:#121417;--white:#e8edf2;--blue:#60a5fa;--muted:#9aa3ae;--red:#f87171;--green:#4ade80}
#hero.compact .deck{grid-template-columns:minmax(0,1fr) clamp(186px,24vw,300px);--size:clamp(88px,15vh,106px)}
#hero.compact #fighter,#hero.compact #dialogue,#hero.compact #selectFighter,#hero.compact .sound-wrap,#hero.compact .vents{display:none}
#hero.compact #activeNodeName,#hero.compact .state,#hero.compact .keys button,#hero.compact .btn-gold,#hero.compact #home,#hero.compact .panel-top{font-family:"Segoe UI",sans-serif;font-style:normal}
#hero.compact .happ-row.selected{background:#163450;color:#dbeafe}
#hero.compact .happ-row.selected:hover{background:#1d4466}
#hero.compact .selected .row-name{color:#f3f8ff}
#hero.compact #connectBtn,#hero.compact .btn-gold{color:#0b1220;background:#60a5fa;box-shadow:inset 1px 1px #93c5fd,inset -1px -2px #2563eb,0 2px #0f172a}
#hero.compact.connected #connectBtn{color:#f8fafc;background:#dc2626;box-shadow:inset 1px 1px #f87171,inset -1px -2px #991b1b,0 2px #0f172a}
.conn-bar{margin:8px 0;gap:6px}
.conn-bar .input{width:190px;max-width:100%}
.conns-list{display:flex;flex-direction:column;gap:4px;max-height:360px;overflow:auto}
.conn-row{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:6px 8px;border:1px solid #444850;border-radius:4px;background:#262930;font-size:12px}
.conn-main{display:flex;flex-direction:column;gap:2px;min-width:0;flex:1}
.conn-title{display:flex;align-items:center;gap:6px;min-width:0}
.conn-host{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--white);font-family:Consolas,monospace}
.conn-meta{display:flex;flex-wrap:wrap;gap:6px;color:var(--muted);font-size:11px}
.conn-badge{padding:1px 5px;border-radius:3px;font-size:10px;font-weight:700;flex:none}
.conn-badge.proxy{background:#1f4e3d;color:#86efac}
.conn-badge.direct{background:#4b3f23;color:#fde68a}
.conn-badge.block{background:#5c2626;color:#fca5a5}
.conn-actions{display:flex;gap:4px;flex:none}
.row-title{display:flex;align-items:center;gap:4px;min-width:0}
.bal-history{display:flex;flex-direction:column;gap:2px;max-height:130px;overflow:auto;font:11.5px Consolas,monospace;color:var(--muted)}
.bal-hist-row{white-space:normal;overflow-wrap:anywhere;flex-shrink:0;line-height:1.45}

#tab-auto .card{width:100%;max-width:1120px;flex-shrink:0;margin-inline:auto;padding-top:0;border-top:none}
#tab-auto #generalDeck,#tab-auto #updateCard{max-width:810px}
#settingsNav{display:flex;margin-right:auto;margin-left:20px;gap:6px}
#settingsNav button{font:600 13px "Segoe UI";color:#c3c6cb;padding:5px 13px}
#settingsNav button:hover,#watchBar button:hover,.group-fast:hover{color:var(--white);background:#383d43}
#settingsNav button[aria-pressed=true]{color:var(--blue);background:var(--screen);box-shadow:inset 0 -2px var(--blue)}
.serviceHeading{margin-top:12px;border-top:1px solid var(--border);padding-top:18px}
#updateCard .kv{justify-content:flex-start}
#updateCard .kv span{flex:0 0 130px}
#updateCard .kv code{min-width:0;white-space:normal}
#updateCard .row{flex-wrap:wrap}
#updateHint{color:var(--muted);font:13px "Segoe UI"}
.speedCell,.uptimeCell{text-align:right}
.serviceCell{text-align:center}
.happ-row .speedCell,.happ-row .serviceCell,.happ-row .uptimeCell{font:13px Consolas}
.serviceCell.good{color:var(--green)}
.serviceCell.partial{color:var(--blue)}
.group-fast{font:600 12px "Segoe UI";color:#edc58b;margin-left:auto;margin-right:8px;padding:3px 8px;flex:none}
.toggle-group{min-width:0}
.group-header .more{flex:none}
#watchBar{display:flex;align-items:center;gap:10px;min-height:33px;padding:0 7px;background:#1c2024;border-top:1px solid #41454b;font:13px Consolas;flex:none}
#watchBar button{font:600 12px "Segoe UI";padding:5px 8px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#watchProfile{color:var(--blue);flex:none}
#watchTime{min-width:0;overflow:hidden;text-overflow:ellipsis;color:#c8ccd1;white-space:nowrap;flex:1}
#watchGame{color:var(--green);min-width:0}
#watchUpdate{color:var(--blue);flex:none}
#watchProfile.off{color:#bbc0c6}
@media(max-width:940px){
 .columns,.happ-row{grid-template-columns:minmax(0,1.25fr) minmax(0,1fr) 60px minmax(70px,.55fr) 59px 100px 58px;gap:6px;padding:0 6px}
 .speedCell,.uptimeCell{display:none}
 #watchBar{font-size:12px;gap:4px}
 #watchBar button{padding-inline:5px}
}
@media(min-width:1350px){
 .columns,.happ-row{grid-template-columns:minmax(0,1.1fr) minmax(0,1fr) .4fr .6fr .34fr .34fr .6fr .34fr 60px;gap:22px;padding-inline:18px}
}
#balanceDeck{gap:8px}
#balanceDeck h2{font:19px Russo,sans-serif}
.balanceBar{position:sticky;top:-16px;z-index:2;background:var(--screen);box-shadow:0 6px var(--screen)}
.balanceHead{gap:10px 14px}
.balanceActions{margin-left:auto;gap:8px;flex-wrap:nowrap}
#autoDraft{font-size:13px;color:var(--blue)}
#autoDraftMessage:not(:empty){margin-top:6px;color:var(--red);font-size:13px}
#saveAutoBtn kbd,.balanceBar.editing #saveAutoBtn span,.balanceBar.editing #autoNotice{display:none}
.balanceBar.editing #saveAutoBtn kbd{display:inline;margin-left:4px}
#balanceDeck [aria-invalid=true]{border-color:var(--red);outline-color:var(--red)}
#balanceDeck input,#balanceDeck textarea{scroll-margin-block:102px 10px}
#settingsNav [data-settings=balanceDeck].changed::after{content:" ●";color:var(--blue)}
#autoSwitch{padding:6px 12px 6px 9px;min-width:94px;background:#303339;border:1px solid #676a70;box-shadow:inset 0 -2px #1a1c20;border-radius:3px}
#autoSwitch:hover{border-color:var(--blue)}
#autoSwitch input{height:20px;width:20px;accent-color:var(--green)}
#autoSwitch b{font:15px Russo,sans-serif}
#autoSwitch.on{background:#203729;border-color:#62946a;color:var(--green)}
#autoSwitch.busy{color:var(--blue)}
#autoNotice{font-size:13px;color:var(--muted)}
#autoNotice.error,#balancerState.error{color:var(--red)}
#balancerState.off,#balancerState.hold{color:var(--blue)}
.balanceReadout{background:#0e1013;border:1px solid #393e43;border-left:4px solid var(--blue);padding:8px 14px;display:flex;flex-direction:column;gap:6px;color:#c3c6cb}
.balanceReadout .row{gap:8px 26px}
.balanceReadout b,#balancerMetrics{font:14px Consolas,monospace}
.balanceReadout b{color:var(--white);margin-left:5px}
#guardianStatus,#packageStatus{font:13px Consolas,monospace;color:#99dca1;overflow-wrap:anywhere}
#guardianStatus.warning,#packageStatus.held{color:var(--blue)}
#connectionSource{color:var(--white)}
#autoProfile{color:var(--blue);font:15px Russo,sans-serif}
#balancerMetrics{font-size:13px;line-height:1.45}
.balanceColumns{display:grid;grid-template-columns:minmax(0,1.45fr) minmax(0,1fr);gap:20px}
.balanceSetup,.balanceSide,.balanceOptions{display:flex;flex-direction:column;min-width:0;gap:8px}
.balanceSide{border-left:1px solid var(--border);padding-left:18px}
#balanceDeck.inactive .balanceOptions{opacity:.65}
#balanceDeck.inactive .balanceOptions:focus-within{opacity:1}
.tuneGrid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:4px 16px}
.tune{display:flex;align-items:center;justify-content:space-between;gap:5px;color:#d4d6da;font-size:13px}
.tune input{width:75px;flex-shrink:0;text-align:right;font:14px Consolas,monospace;padding:4px 5px}
#asGames{height:82px;line-height:1.3}
#balanceDeck .bal-history{max-height:175px;font-size:12px;gap:6px;color:#c4c6ca}
#balanceDeck .bal-hist-row{padding-bottom:5px;border-bottom:1px solid var(--border)}
#balanceDeck .bal-hist-row:first-child{color:var(--white)}
@media(max-width:940px){
 .balanceActions{margin-left:0}
 .balanceBar.editing .balanceActions{margin-left:auto}
 .balanceBar.editing #autoDraft,.balanceBar.editing #saveAutoBtn kbd{display:none}
 .balanceColumns{grid-template-columns:minmax(0,1fr);gap:12px}
 .balanceSide{padding:10px 0 0;border-left:0;border-top:1px solid var(--border)}
 .tuneGrid{column-gap:24px}
}
</style>
