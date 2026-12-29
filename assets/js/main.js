// main.js
// purpose: app bootstrap + data loading + render orchestration

import { loadCSV, normalizeDirectoryRow, normalizeEventRow } from "./data.js?v=search-perf-20261229-1";
import { state, setIndexQuery, setEventsQuery, setIndexEventsQuery, setIndexDistanceMiles, setIndexDistanceFrom, setEventsDistanceMiles, setEventsDistanceFrom } from "./state.js?v=20260212-902";
import { filterEvents } from "./filters.js?v=search-perf-20261229-1";
import { renderEventsGroups, renderIndexEventsGroups } from "./render.js?v=search-perf-20261229-1";

import { $ } from "./utils/dom.js?v=20260210-911";
import { applyDistanceFilter } from "./utils/geo.js?v=20260212-902";
import { initEventsPills, initIndexPills } from "./ui/pills.js?v=20260210-911";
import { wireSearch, wireSearchSuggestions } from "./ui/search.js?v=search-perf-20261229-1";
import { closePricingPopup, wirePricingPopup } from "./ui/pricing.js";
import { activeEventsState, setActiveEventsQuery, setViewUI, wireViewToggle } from "./ui/viewToggle.js?v=r2-live-20261223-1";
import { dirToIndexEventRow, ensureDistanceOriginOptions, filterIndexDirectoryAsEvents, syncDistanceUIFromState } from "./indexDirectory.js";

let directoryRows = [];
let eventRows = [];
let didRender = false;
let indexRowsBySource = new WeakMap();

// Keep the input/state synchronous; delay only the expensive result update.
// Each pane owns its timer so a view switch cannot apply text to the wrong pane.
const SEARCH_DELAY_MS = 180;
const pendingSearch = new Map();
const previousResults = new Map();

function sameRows(a, b){
  return a === b || (!!a && a.length === b.length && a.every((row, i) => row === b[i]));
}

function updateResults(view, rows, rootId, renderGroups, dayKey = null){
  const root = $(rootId);
  if(!root) return;
  const previous = previousResults.get(view);
  if(previous?.root === root && previous.dayKey === dayKey && sameRows(previous.rows, rows)) return;
  renderGroups(root, rows);
  previousResults.set(view, { root, rows, dayKey });
}

function updateStatus(id, value){
  const el = $(id);
  if(el && el.textContent !== value) el.textContent = value;
}

function cancelSearchRender(view){
  if(pendingSearch.has(view)) clearTimeout(pendingSearch.get(view));
  pendingSearch.delete(view);
}

function renderView(view){
  didRender = true;
  closePricingPopup();
  if(view === "events") renderEventsView();
  else if(view === "index") renderIndexView();
}

function scheduleSearchRender(view){
  cancelSearchRender(view);
  pendingSearch.set(view, setTimeout(() => {
    pendingSearch.delete(view);
    renderView(view);
  }, SEARCH_DELAY_MS));
}

function flushSearchRender(view){
  if(!pendingSearch.has(view)) return;
  cancelSearchRender(view);
  renderView(view);
}

function syncIndexDistanceUI(){
  ensureDistanceOriginOptions();
  syncDistanceUIFromState($, state);
}

function syncEventsDistanceUI(){
  const distWrap = $("eventsSearchSuggestEventsDistance");
  if(!distWrap) return;
  const seg = distWrap.querySelector(".iosSeg");
  const btns = distWrap.querySelectorAll(".iosSeg__btn");
  if(seg && btns && btns.length){
    const miles = Number(state.events.distMiles || 15);
    seg.dataset.selected = String(miles);
    btns.forEach((b)=>{
      const m = Number(b.dataset.miles);
      const on = (m === miles);
      b.classList.toggle("is-active", on);
      b.setAttribute("aria-pressed", on ? "true" : "false");
    });
  }
}

function setSearchQueryForActiveView(val){
  setActiveEventsQuery(val, { setIndexEventsQuery, setEventsQuery });
}


function renderEventsView(){
  const distRes = applyDistanceFilter(
    eventRows,
    Number(state.events.distMiles) || 15,
    state.events.distFrom,
    () => {
      if(!pendingSearch.has("events")) renderView("events");
    }
  );

  const evFiltered = filterEvents(distRes.rows, state);
  const now = new Date();
  const dayKey = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  updateResults("events", evFiltered, "eventsRoot", renderEventsGroups, dayKey);

  const pending = distRes.active ? Number(distRes.pending) || 0 : 0;
  updateStatus("eventsStatus", pending > 0
    ? `${evFiltered.length} events (locating ${pending}…)`
    : `${evFiltered.length} events`);
}

function renderIndexView(){
  const distRes = applyDistanceFilter(
    directoryRows,
    Number(state.indexEvents.distMiles) || 15,
    state.indexEvents.distFrom,
    () => {
      if(!pendingSearch.has("index")) renderView("index");
    }
  );

  const idxRows = distRes.rows.map(row => indexRowsBySource.get(row));
  const idxFiltered = filterIndexDirectoryAsEvents(idxRows, state.indexEvents);
  updateResults("index", idxFiltered, "indexEventsRoot", renderIndexEventsGroups);

  const pending = distRes.active ? Number(distRes.pending) || 0 : 0;
  updateStatus("status", pending > 0
    ? `${idxFiltered.length} gyms (locating ${pending}…)`
    : `${idxFiltered.length} gyms`);
}

function render(){
  // Explicit actions (clear, quick search, ZIP, pills) must stay immediate,
  // including any outstanding typed query; avoid a stale timer repaint later.
  cancelSearchRender("events");
  cancelSearchRender("index");
  didRender = true;
  closePricingPopup();
  renderEventsView();
  renderIndexView();
}


async function init(){
  const { applyCustomization } = await import(`../../customization.js?v=${Date.now()}`);
  applyCustomization();

  wireViewToggle({ $, onIndexViewOpen: syncIndexDistanceUI });
  wirePricingPopup();

  wireSearch({
    $,
    setIndexQuery,
    setIndexEventsQuery,
    setActiveEventsQuery: setSearchQueryForActiveView,
    setIndexDistanceMiles,
    isIndexView: () => state.view === "index",
    isEventsView: () => state.view === "events",
    clearIndexDistance: () => {
      setIndexDistanceFrom("");
      const inZip = $("distanceOriginInput");
      if(inZip) inZip.value = "";
    },
    clearEventsDistance: () => {
      setEventsDistanceFrom("");
      const inZip = $("eventsDistanceOriginInput");
      if(inZip) inZip.value = "";
    },
    render,
    scheduleSearchRender,
    flushSearchRender,
  });

  wireSearchSuggestions({
    $,
    setActiveEventsQuery: setSearchQueryForActiveView,
    setIndexDistanceMiles,
    setEventsDistanceMiles,
    isEventsView: () => state.view === "events",
    isIndexView: () => state.view === "index",
    onIndexViewOpen: syncIndexDistanceUI,
    onEventsViewOpen: syncEventsDistanceUI,
    onIndexDistanceSelectOrigin: (label) => {
      setIndexDistanceFrom(label);
      render();
    },
    onEventsDistanceSelectOrigin: (label) => {
      setEventsDistanceFrom(label);
      render();
    },
    setIndexEventsQuery,
    setEventsQuery,
    render,
  });


  if(!state.view) state.view = "events";
  setViewUI(state.view, { $, onIndexViewOpen: syncIndexDistanceUI });

  $("status").textContent = "Loading...";
  $("eventsStatus").textContent = "Loading...";

  const [dirRaw, evRaw] = await Promise.all([
    loadCSV("directory.csv"),
    loadCSV("events.csv").catch(()=>[])
  ]);

  directoryRows = dirRaw.map(normalizeDirectoryRow);
  indexRowsBySource = new WeakMap(directoryRows.map(row => [row, dirToIndexEventRow(row)]));
  eventRows = evRaw.map(normalizeEventRow);

  initEventsPills({
    $,
    getEventRows: () => eventRows,
    activeEventsState,
    isIndexView: () => state.view === "index",
    onChange: render,
  });

  try{
    initIndexPills({
      $,
      state,
      getDirectoryRows: () => directoryRows,
      onChange: render,
    });
  }catch(err){
    console.warn("Index pill wiring skipped:", err);
  }

  render();
}

init().catch((err)=>{
  console.error(err);
  if(didRender) return;
  $("status").textContent = "Failed to load data";
  $("eventsStatus").textContent = "Failed to load data";
});
