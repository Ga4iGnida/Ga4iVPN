<script setup lang="ts">
import FighterDeck from "./FighterDeck.vue";
import ServerList from "./ServerList.vue";
import ImportPanel from "./ImportPanel.vue";
import SplitPanel from "./SplitPanel.vue";
import SettingsPanel from "./SettingsPanel.vue";
import JournalPanel from "./JournalPanel.vue";
import ArcadeDialogs from "./ArcadeDialogs.vue";
</script>

<template>

  <main id="hero">

    <FighterDeck />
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
      <ServerList />
      <!-- TAB: IMPORT -->
      <ImportPanel />

      <!-- TAB: SPLIT-TUN -->
      <SplitPanel />

      <!-- TAB: AUTO-SWITCH -->
      <SettingsPanel />

      <!-- TAB: LOGS -->
      <JournalPanel />
    </aside>
    <footer><button id="home">♂ GA4iVPN</button><nav>
        <button data-open="nodes">Серверы</button>
        <button data-open="import" title="Импорт (Ctrl+I)">Импорт</button>
        <button data-open="split">Split-TUN</button>
        <button data-open="auto">Настройки</button>
        <button data-open="logs">Журнал</button>
      </nav><span id="statusCount">Серверов <b id="count"></b></span><button id="updateBadge" title="Проверить обновления">v—</button><button data-open="logs" id="liveState"></button><button id="resize" title="Изменить размер">◢</button></footer>
  </main>
  <ArcadeDialogs />

</template>
<style src="./arcade.css"></style>
