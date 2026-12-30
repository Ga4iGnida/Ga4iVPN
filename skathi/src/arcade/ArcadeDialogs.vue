<template>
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
      <p id="fighterHint" class="hint"></p>
      <div id="fighterChoices" role="radiogroup" aria-label="Боец" class="intro-list"></div>
      <p class="hint"><kbd>F3</kbd> — звук, наведение на иконку — громкость. ПКМ по серверу или группе — меню действий. Kill Switch и Split-TUN настраиваются в своих вкладках.</p>
      <div class="row space-between">
        <label class="switch"><input type="checkbox" id="introSkipCheck" /> Не показывать при запуске</label>
        <div class="row">
          <button class="btn" id="introCancelBtn">Отмена</button>
          <button class="btn btn-gold" id="introOkBtn">Применить</button>
        </div>
      </div>
    </div>
  </div>
</template>
