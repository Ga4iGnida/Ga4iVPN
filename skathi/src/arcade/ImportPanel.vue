<template>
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
</template>
