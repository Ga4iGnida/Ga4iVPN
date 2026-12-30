<template>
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
</template>
