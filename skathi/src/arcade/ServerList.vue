<template>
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
</template>
