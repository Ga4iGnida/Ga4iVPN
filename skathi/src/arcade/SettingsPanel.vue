<template>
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
</template>
