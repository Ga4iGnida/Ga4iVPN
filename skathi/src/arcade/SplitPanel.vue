<template>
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
</template>
