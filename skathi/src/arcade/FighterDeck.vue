<template>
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
    <button id="fighterHelp" type="button" aria-label="Бойцы и режимы" aria-haspopup="dialog"
            aria-controls="introModal" title="Бойцы и режимы">
      <svg width="18" height="18" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.7" aria-hidden="true">
        <circle cx="10" cy="10" r="8"/><path d="M8 9h2v5m-2 0h4M10 5v2"/>
      </svg>
    </button>
  </section>
  <button id="connectionAlert" class="hidden">
    <span id="connectionMessage" role="status"></span><b id="connectionAction"></b>
  </button>
</template>
