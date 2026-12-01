/**
 * frontend/js/components/profileWinRecords.js
 *
 * The "Win Records Report" component — Profile-only. Renders a compact
 * premium table (latest 10) into #pwr-root on the Profile screen, and the
 * full paginated history into #pwr-full-root on the dedicated
 * #screen-fullRecords screen reached via "View All Records".
 *
 * WHY THIS IS ITS OWN MODULE (Problem 5): previously this was one big
 * card-per-record renderer (renderColorWinList in index.html) that lived
 * as a stray top-level child of #app — outside every .screen div — so it
 * rendered on literally every page regardless of navigation (Problem 2).
 * This module is deliberately self-contained and Profile-scoped: index.html
 * only ever calls the three functions exposed at the bottom
 * (renderProfileWinRecords / refreshProfileWinRecords /
 * destroyProfileWinRecords, plus renderFullWinRecords for the Records
 * page) — it never reaches into this module's internals, and this module
 * never touches the DOM unless one of those functions is explicitly
 * called by navTo() while Profile or the Records screen is active.
 *
 * DATA SOURCE (Problems 3 & 4): there is no server-side "win records" API
 * in this app today — `winRecords` is a plain in-memory array (loaded
 * from local device storage by loadWinRecords() in index.html, unshifted
 * on every new entry so index 0 is always the latest). This module treats
 * that array exactly like a "GET latest N records" API: it never mutates
 * or re-fetches it, it only reads a slice — `getLatest(10)` for Profile,
 * `getPage(page, pageSize)` for the Records screen — so Profile never
 * pays the cost of rendering (or, if this app grows a real backend later,
 * fetching) the full history, only the Records screen does. Both call
 * sites share the exact same row-rendering function (`renderRows`) —
 * nothing is duplicated between the two screens.
 */

(function () {
  "use strict";

  const PAGE_SIZE_PROFILE = 10;
  const PAGE_SIZE_FULL = 20;

  // Tracks whether the Profile table is the one currently on screen, so
  // refreshProfileWinRecords() (called from all over index.html whenever a
  // win/pick is logged, edited, or deleted) can skip doing any DOM work at
  // all when the user is elsewhere — this is the "avoid unnecessary work
  // when not on Profile" requirement, translated into a component with no
  // backend API to actually avoid calling.
  let _profileActive = false;
  let _fullPage = 1;

  function getRecords() {
    // Reads the SAME global array index.html already owns and populates
    // (window.winRecords is declared with `let` in the main inline
    // script, which — being a classic, non-module <script> — shares one
    // global lexical scope with this externally-loaded script, so the
    // bare name `winRecords` resolves correctly as long as this file is
    // included after that script runs). Already latest-first (unshift on
    // insert), so no sort is needed here.
    try {
      return (typeof winRecords !== "undefined" && Array.isArray(winRecords)) ? winRecords : [];
    } catch (e) {
      return [];
    }
  }

  function getColors() {
    try {
      return (typeof COLORS !== "undefined" && Array.isArray(COLORS)) ? COLORS : [];
    } catch (e) {
      return [];
    }
  }

  function gameLabel(entry) {
    const mc = entry.matchCount || 0;
    if (mc >= 3) return "Triple";
    if (mc === 2) return "Double";
    if (mc === 1) return "Single";
    return "No Match";
  }

  function dateShort(entry) {
    // entry.dateLabel is already a human label (e.g. "Jul 15, 2026") from
    // the existing data layer — take just the "Mon DD" portion to match
    // the compact table's width. Falls back gracefully if the format
    // ever differs.
    const raw = entry.dateLabel || "";
    const m = raw.match(/^([A-Za-z]{3})[a-z]*\s+(\d{1,2})/);
    return m ? `${m[1]} ${m[2]}` : (raw || "—");
  }

  function diceHtml(ids, colors) {
    if (!ids || !ids.length) return '<span style="color:var(--text3);font-size:11px">—</span>';
    return '<span class="pwr-dice-row">' + ids.map(id => {
      const col = colors.find(c => c.id === id);
      if (!col) return "";
      return `<span class="pwr-dice" style="background:${col.hex}22;border-color:${col.hex}66">${col.icon}</span>`;
    }).join("") + "</span>";
  }

  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  /**
   * Renders the <table> markup for a given slice of records. Shared
   * verbatim by both the Profile card and the full Records page — the
   * ONLY difference between the two call sites is which slice of
   * `getRecords()` gets passed in and whether a footer/pagination is shown.
   */
  function renderRows(records) {
    const colors = getColors();
    if (!records.length) {
      return `<div class="pwr-empty">
        <div style="font-size:28px;margin-bottom:6px">🎲</div>
        <div style="font-size:12px;font-weight:700;color:var(--text2)">No win records yet</div>
        <div style="font-size:11px;margin-top:4px;line-height:1.5">Log an actual Color Game result to start building your history here.</div>
      </div>`;
    }
    const rows = records.map(entry => {
      const isWin = !!(entry.won || (entry.matchCount && entry.matchCount > 0));
      const aiIds = (entry.aiPicks && entry.aiPicks.length ? entry.aiPicks : entry.picks) || [];
      return `<tr>
        <td>${escapeHtml(dateShort(entry))}</td>
        <td><span class="pwr-game-pill">${escapeHtml(gameLabel(entry))}</span></td>
        <td>${diceHtml(entry.actualDice, colors)}</td>
        <td>${diceHtml(aiIds, colors)}</td>
        <td>${entry.matchCount || 0}/3</td>
        <td><span class="pwr-win-badge">${isWin ? "✅" : "❌"}</span></td>
      </tr>`;
    }).join("");

    return `<div class="pwr-scroll"><table class="pwr-table">
      <thead><tr>
        <th>Date</th><th>Game</th><th>Actual</th><th>AI Pick</th><th>Match</th><th>Win</th>
      </tr></thead>
      <tbody>${rows}</tbody>
    </table></div>`;
  }

  /** Profile card: latest 10, "Showing 10 of N" + View All Records button. */
  function renderProfileWinRecords() {
    _profileActive = true;
    const root = document.getElementById("pwr-root");
    if (!root) { console.warn("[profileWinRecords] #pwr-root not found — Profile markup may be out of sync."); return; }

    const all = getRecords();
    const latest = all.slice(0, PAGE_SIZE_PROFILE);

    root.innerHTML = `<div class="pwr-container">
      ${renderRows(latest)}
      ${all.length ? `<div class="pwr-footer">
        <span>Showing ${latest.length} of ${all.length} record${all.length === 1 ? "" : "s"}</span>
        ${all.length > latest.length ? `<button class="pwr-viewall-btn" onclick="navTo('fullRecords')">View All Records</button>` : ""}
      </div>` : ""}
    </div>`;
  }

  /**
   * Called from every data-mutation call site in index.html (after logging
   * a win, editing, or deleting an entry) via renderWinRecords(). Only
   * does DOM work if the Profile screen is the one currently showing —
   * everywhere else this is a no-op, which is the "stop refreshing when
   * the user leaves Profile" / "avoid unnecessary work" requirement.
   */
  function refreshProfileWinRecords() {
    if (!_profileActive) return;
    renderProfileWinRecords();
  }

  /** Records screen: full history, real pagination. */
  function renderFullWinRecords(page) {
    _fullPage = Math.max(1, page || _fullPage || 1);
    const root = document.getElementById("pwr-full-root");
    if (!root) { console.warn("[profileWinRecords] #pwr-full-root not found."); return; }

    const all = getRecords();
    const totalPages = Math.max(1, Math.ceil(all.length / PAGE_SIZE_FULL));
    if (_fullPage > totalPages) _fullPage = totalPages;
    const start = (_fullPage - 1) * PAGE_SIZE_FULL;
    const slice = all.slice(start, start + PAGE_SIZE_FULL);

    root.innerHTML = `<div class="pwr-container">
      ${renderRows(slice)}
      ${all.length ? `<div class="pwr-footer">
        <span>Showing ${start + 1}–${start + slice.length} of ${all.length} records</span>
      </div>
      <div class="pwr-pagination">
        <button class="pwr-page-btn" ${_fullPage <= 1 ? "disabled" : ""} onclick="renderFullWinRecords(${_fullPage - 1})">‹</button>
        <span class="pwr-page-info">Page ${_fullPage} of ${totalPages}</span>
        <button class="pwr-page-btn" ${_fullPage >= totalPages ? "disabled" : ""} onclick="renderFullWinRecords(${_fullPage + 1})">›</button>
      </div>` : ""}
    </div>`;
  }

  /**
   * Called from navTo() the instant the user navigates away from Profile
   * or the Records screen: clears the DOM (no stale table left mounted),
   * flips the "am I on Profile" flag off so refreshProfileWinRecords()
   * becomes a no-op again, and resets pagination for next time.
   */
  function destroyProfileWinRecords() {
    _profileActive = false;
    _fullPage = 1;
    const root = document.getElementById("pwr-root");
    if (root) root.innerHTML = "";
    const fullRoot = document.getElementById("pwr-full-root");
    if (fullRoot) fullRoot.innerHTML = "";
  }

  // Exposed globally (classic <script>, no bundler/module system in this
  // app) — index.html's navTo() and renderWinRecords() call these three
  // (plus renderFullWinRecords, used by the pager buttons' inline
  // onclick=) and nothing else in this file.
  window.renderProfileWinRecords = renderProfileWinRecords;
  window.refreshProfileWinRecords = refreshProfileWinRecords;
  window.destroyProfileWinRecords = destroyProfileWinRecords;
  window.renderFullWinRecords = renderFullWinRecords;
})();
