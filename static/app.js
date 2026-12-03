(() => {
  "use strict";

  const RANKS = ["A", "K", "Q", "J", "T", "9", "8", "7", "6", "5", "4", "3", "2"];
  const SUITS = [
    { code: "s", symbol: "♠", name: "Пики" },
    { code: "h", symbol: "♥", name: "Червы" },
    { code: "d", symbol: "♦", name: "Бубны" },
    { code: "c", symbol: "♣", name: "Трефы" },
  ];
  const POSITIONS = ["BTN", "SB", "BB", "UTG", "UTG+1", "MP", "HJ", "CO"];

  const appState = {
    roomId: null,
    playerId: null,
    nickname: localStorage.getItem("pokersquad_nick") || "",
    ws: null,
    wsPingTimer: null,
    wsReconnectTimer: null,
    reconnectAttempts: 0,
    room: null,
    clientSeq: 0,
    ackSeq: 0,
    pickTarget: null, // { kind: 'board' | 'player' | 'dead', playerId?, slot? }
    matrixData: null,
    deckColorMode: localStorage.getItem("pokersquad_colors") || "four",
    deadRowOpen: false,
  };

  // DOM helpers
  const $ = (id) => document.getElementById(id);
  const esc = (str) =>
    String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");

  function pluralRu(n, one, few, many) {
    const v = Math.abs(Math.trunc(n));
    if (v % 10 === 1 && v % 100 !== 11) return one;
    if (v % 10 >= 2 && v % 10 <= 4 && !(v % 100 >= 12 && v % 100 <= 14)) return few;
    return many;
  }

  function showToast(msg, type = "info") {
    const container = $("toast-container");
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = msg;
    container.appendChild(el);
    setTimeout(() => {
      el.remove();
    }, 3600);
  }

  function applyDeckColorMode() {
    document.body.classList.remove("four-color", "two-color");
    document.body.classList.add(appState.deckColorMode === "two" ? "two-color" : "four-color");
    const btn = $("toggle-deck-color-btn");
    if (btn) {
      btn.textContent = appState.deckColorMode === "two" ? "🎨 2 цвета" : "🎨 4 цвета";
    }
  }

  function displayRank(r) {
    return r === "T" ? "10" : r;
  }

  function suitSymbol(s) {
    const found = SUITS.find((x) => x.code === s);
    return found ? found.symbol : "";
  }

  function formatCardHTML(code) {
    if (!code || code === "??") return "";
    const r = displayRank(code[0]);
    const s = code[1];
    return `<span class="card-rank suit-${s}">${r}</span><span class="card-suit-big suit-${s}">${suitSymbol(s)}</span>`;
  }

  function formatCardText(code) {
    if (!code || code === "??") return "??";
    return `${displayRank(code[0])}${suitSymbol(code[1])}`;
  }

  function formatCardChipHTML(code) {
    if (!code) return "";
    const s = code[1];
    return `<span class="suit-${s}" style="font-weight:800">${displayRank(code[0])}${suitSymbol(s)}</span>`;
  }

  function normalizeQuickCard(raw) {
    let val = raw.trim().replace(/\s+/g, "");
    if (!val) return null;
    if (val.startsWith("10")) val = "T" + val.slice(2);
    if (val.length !== 2) return null;
    const r = val[0].toUpperCase();
    const s = val[1].toLowerCase();
    if (!RANKS.includes(r) || !"shdc".includes(s)) return null;
    return r + s;
  }

  function applyOptimistic(payload) {
    const r = appState.room;
    if (!r) return false;
    const t = payload.type;
    let changed = true;

    if (t === "set_card") {
      const p = r.players.find((x) => x.id === payload.player_id);
      if (p && (payload.slot === 0 || payload.slot === 1)) {
        p.cards[payload.slot] = payload.card || "";
        p.has_cards = Boolean(p.cards[0] && p.cards[1]);
      }
    } else if (t === "clear_player_cards") {
      const p = r.players.find((x) => x.id === payload.player_id);
      if (p) {
        p.cards = ["", ""];
        p.has_cards = false;
      }
    } else if (t === "set_board_card") {
      if (payload.slot >= 0 && payload.slot <= 4) {
        r.board[payload.slot] = payload.card || "";
      }
    } else if (t === "clear_board") {
      r.board = ["", "", "", "", ""];
    } else if (t === "toggle_dead_card") {
      const c = payload.card;
      if (c) {
        const idx = r.dead_cards.indexOf(c);
        if (idx >= 0) r.dead_cards.splice(idx, 1);
        else r.dead_cards.push(c);
      }
    } else if (t === "clear_dead_cards") {
      r.dead_cards = [];
    } else if (t === "toggle_fold") {
      const p = r.players.find((x) => x.id === payload.player_id);
      if (p) p.folded = !p.folded;
    } else if (t === "set_opponent_count") {
      const cnt = Math.max(0, Math.min(8, Number(payload.count || 0)));
      const cur = r.unknown_opponents.length;
      if (cnt > cur) {
        for (let i = cur; i < cnt; i++) {
          r.unknown_opponents.push({ id: `opp-tmp-${i + 1}`, name: `Оппонент ${i + 1}`, folded: false });
        }
      } else if (cnt < cur) {
        r.unknown_opponents = r.unknown_opponents.slice(0, cnt);
      }
      r.active_unknown_opponents = r.unknown_opponents.filter((o) => !o.folded).length;
    } else if (t === "toggle_opponent_fold") {
      const o = r.unknown_opponents.find((x) => x.id === payload.opponent_id);
      if (o) {
        o.folded = !o.folded;
        r.active_unknown_opponents = r.unknown_opponents.filter((x) => !x.folded).length;
      }
    } else if (t === "reset_opponents_folds") {
      r.unknown_opponents.forEach((o) => {
        o.folded = false;
      });
      r.active_unknown_opponents = r.unknown_opponents.length;
    } else if (t === "set_pot_info") {
      r.pot = Math.max(0, Number(payload.pot || 0));
      r.to_call = Math.max(0, Number(payload.to_call || 0));
    } else if (t === "set_position") {
      const p = r.players.find((x) => x.id === payload.player_id);
      if (p) p.position = payload.position;
    } else if (t === "set_mode") {
      r.mode = payload.mode;
      if (r.mode === "team") r.revealed = false;
    } else if (t === "toggle_reveal") {
      r.revealed = !r.revealed;
    } else if (t === "set_nickname") {
      const p = r.players.find((x) => x.id === payload.player_id);
      if (p) p.nickname = payload.nickname;
    } else {
      changed = false;
    }
    return changed;
  }

  function sendWS(payload) {
    if (appState.ws && appState.ws.readyState === WebSocket.OPEN) {
      appState.clientSeq += 1;
      const msg = { ...payload, client_seq: appState.clientSeq };
      appState.ws.send(JSON.stringify(msg));
      if (applyOptimistic(payload)) {
        renderRoom();
      }
    } else {
      showToast("Нет соединения с сервером — переподключаемся...", "error");
    }
  }

  // Lobby setup & API
  function initLobby() {
    applyDeckColorMode();
    if (appState.nickname) {
      $("create-nickname").value = appState.nickname;
      $("join-nickname").value = appState.nickname;
    }

    document.querySelectorAll("[data-lobby-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = btn.getAttribute("data-lobby-tab");
        document.querySelectorAll("[data-lobby-tab]").forEach((b) => b.classList.toggle("active", b === btn));
        $("create-room-form").classList.toggle("hidden", target !== "create");
        $("join-room-form").classList.toggle("hidden", target !== "join");
      });
    });

    $("create-opp-minus").addEventListener("click", () => {
      const inp = $("create-opponents");
      inp.value = Math.max(0, Number(inp.value) - 1);
    });
    $("create-opp-plus").addEventListener("click", () => {
      const inp = $("create-opponents");
      inp.value = Math.min(8, Number(inp.value) + 1);
    });

    $("create-room-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      await createAndEnterRoom(false);
    });

    $("demo-room-btn").addEventListener("click", async () => {
      await createAndEnterRoom(true);
    });

    $("join-room-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const code = $("join-room-code").value.trim().toUpperCase();
      const nick = $("join-nickname").value.trim() || "Игрок";
      if (!code) return;
      try {
        const res = await fetch("/api/rooms/join", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ room_id: code, nickname: nick }),
        });
        const data = await res.json();
        if (!res.ok) {
          showToast(data.detail || "Комната не найдена", "error");
          return;
        }
        const savedKey = `pokersquad_room_${data.room_id}`;
        const existingPid = localStorage.getItem(savedKey);
        enterRoom(data.room_id, existingPid || data.player_id, nick);
      } catch (err) {
        showToast("Ошибка подключения к серверу", "error");
      }
    });

    // Check ?room=CODE in URL
    const params = new URLSearchParams(window.location.search);
    const urlRoom = params.get("room");
    if (urlRoom) {
      const cleanCode = urlRoom.trim().toUpperCase();
      const savedPid = localStorage.getItem(`pokersquad_room_${cleanCode}`);
      if (savedPid && appState.nickname) {
        enterRoom(cleanCode, savedPid, appState.nickname);
      } else {
        $("tab-btn-join").click();
        $("join-room-code").value = cleanCode;
        setTimeout(() => $("join-nickname").focus(), 50);
      }
    }
  }

  async function createAndEnterRoom(isDemo) {
    const nickname = $("create-nickname").value.trim() || (isDemo ? "Алекс" : "Хозяин стола");
    const roomName = $("create-room-name").value.trim() || "Вечерний покер";
    const opponents = Number($("create-opponents").value || 3);
    const mode = document.querySelector('input[name="room-mode"]:checked')?.value || "team";

    try {
      const res = await fetch("/api/rooms", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: roomName,
          nickname,
          mode,
          unknown_opponents: opponents,
          demo: isDemo,
        }),
      });
      const data = await res.json();
      if (!res.ok) {
        showToast(data.detail || "Не удалось создать стол", "error");
        return;
      }
      enterRoom(data.room_id, data.player_id, nickname);
    } catch (err) {
      showToast("Ошибка создания комнаты", "error");
    }
  }

  function enterRoom(roomId, playerId, nickname) {
    appState.roomId = roomId;
    appState.playerId = playerId;
    appState.nickname = nickname;
    appState.reconnectAttempts = 0;
    appState.clientSeq = 0;
    appState.ackSeq = 0;

    localStorage.setItem("pokersquad_nick", nickname);
    localStorage.setItem(`pokersquad_room_${roomId}`, playerId);

    const url = new URL(window.location.href);
    url.searchParams.set("room", roomId);
    window.history.replaceState({}, "", url.toString());

    $("lobby-view").classList.add("hidden");
    $("room-view").classList.remove("hidden");

    connectWebSocket();
    loadPreflopMatrix();
  }

  function leaveRoom() {
    if (appState.wsReconnectTimer) clearTimeout(appState.wsReconnectTimer);
    if (appState.wsPingTimer) clearInterval(appState.wsPingTimer);
    if (appState.ws) {
      appState.ws.onclose = null;
      appState.ws.close();
      appState.ws = null;
    }
    appState.roomId = null;
    appState.room = null;
    closePicker();

    const url = new URL(window.location.href);
    url.searchParams.delete("room");
    window.history.replaceState({}, "", url.toString());

    $("room-view").classList.add("hidden");
    $("lobby-view").classList.remove("hidden");
  }

  function connectWebSocket() {
    if (!appState.roomId) return;
    if (appState.ws) {
      appState.ws.onclose = null;
      appState.ws.close();
    }
    const proto = window.location.protocol === "https:" ? "wss" : "ws";
    const qs = new URLSearchParams({
      player_id: appState.playerId || "",
      nickname: appState.nickname || "Игрок",
    });
    const wsUrl = `${proto}://${window.location.host}/ws/${appState.roomId}?${qs.toString()}`;
    const ws = new WebSocket(wsUrl);
    appState.ws = ws;

    ws.onopen = () => {
      appState.reconnectAttempts = 0;
      updateConnectionBadge(true);
      if (appState.wsPingTimer) clearInterval(appState.wsPingTimer);
      appState.wsPingTimer = setInterval(() => {
        if (ws.readyState === WebSocket.OPEN) {
          ws.send('{"type":"ping"}');
        }
      }, 20000);
    };

    ws.onmessage = async (event) => {
      try {
        const msg = JSON.parse(event.data);
        if (msg.type === "pong") return;
        if (msg.type === "error") {
          showToast(msg.message, "error");
          // Resync clean server state if an optimistic action was rejected
          if (appState.roomId) {
            try {
              const r = await fetch(`/api/rooms/${appState.roomId}?player_id=${encodeURIComponent(appState.playerId || "")}`);
              if (r.ok) {
                const d = await r.json();
                appState.ackSeq = appState.clientSeq;
                appState.room = d.state;
                renderRoom();
              }
            } catch (_) {}
          }
          return;
        }
        if (msg.type === "state") {
          if (msg.viewer_id) appState.playerId = msg.viewer_id;
          if (typeof msg.ack_seq === "number") {
            appState.ackSeq = Math.max(appState.ackSeq, msg.ack_seq);
          }
          // Avoid overwriting newer in-flight optimistic UI clicks with older server snapshots
          if (appState.ackSeq < appState.clientSeq) {
            return;
          }
          appState.room = msg.state;
          renderRoom();
        }
      } catch (e) {
        console.error("WS parse error", e);
      }
    };

    ws.onclose = (ev) => {
      updateConnectionBadge(false);
      if (appState.wsPingTimer) clearInterval(appState.wsPingTimer);
      if (!appState.roomId || ev.code === 4004) return;
      const delay = Math.min(8000, 1000 * Math.pow(1.5, appState.reconnectAttempts++));
      appState.wsReconnectTimer = setTimeout(connectWebSocket, delay);
    };
  }

  function updateConnectionBadge(online) {
    const badge = $("conn-badge");
    if (!badge) return;
    if (!online) {
      badge.className = "conn-badge offline";
      badge.textContent = "● Переподключение...";
    } else if (appState.clientSeq > appState.ackSeq) {
      badge.className = "conn-badge online";
      badge.textContent = "⚡ Расчёт шансов...";
    } else {
      badge.className = "conn-badge online";
      badge.textContent = "● Онлайн";
    }
  }

  // Rendering
  function renderRoom() {
    const r = appState.room;
    if (!r) return;

    const isWsOpen = Boolean(appState.ws && appState.ws.readyState === WebSocket.OPEN);
    updateConnectionBadge(isWsOpen);

    // Header
    $("hdr-room-name").textContent = r.name;
    $("hdr-room-code").textContent = r.room_id;
    $("hdr-online-count").textContent = `${r.online_count} онлайн`;
    $("hdr-hand-num").textContent = `Раздача #${r.hand_number}`;

    $("toggle-mode-btn").textContent = r.mode === "team" ? "Режим: Командный" : "Режим: Приватный";
    const revBtn = $("toggle-reveal-btn");
    revBtn.classList.toggle("hidden", r.mode !== "private");
    revBtn.textContent = r.revealed ? "🙈 Скрыть карты" : "👁 Вскрытие (Showdown)";

    // Analysis banner
    const an = r.analysis || {};
    const bInfo = an.board_info || {};
    const tips = an.tactical_tips || {};

    $("street-badge-top").textContent = bInfo.street_ru || "Префлоп";
    $("advisor-headline").textContent = tips.headline || "Введите карты игроков за столом";
    $("advisor-subline").textContent = tips.who_plays || "Выберите 2 карманные карты для расчёта шансов.";

    const hasActive = (an.ranked_active || []).length > 0;
    $("team-win-val").textContent = hasActive ? `${an.team_win_or_tie_pct.toFixed(1)}%` : "—";
    $("opp-win-val").textContent =
      hasActive && r.active_unknown_opponents > 0 ? `${an.opponents_win_pct.toFixed(1)}%` : hasActive ? "0.0%" : "—";

    const metricsLabel = document.querySelector("#advisor-metrics .metric-tile.emerald .metric-label");
    if (metricsLabel) {
      metricsLabel.textContent = r.mode === "private" && !r.revealed ? "Ваш шанс на победу" : "Шанс нашей компании";
    }

    // Who plays strip
    const strip = $("who-plays-strip");
    const ranked = an.ranked_active || [];
    if (ranked.length > 0 && (r.mode === "team" || r.revealed)) {
      strip.classList.remove("hidden");
      strip.innerHTML = ranked
        .map((p, idx) => {
          const rec = p.recommendation || {};
          return `
            <div class="rank-chip ${p.is_leader ? "leader" : ""}">
              <span><strong>${idx + 1}. ${esc(p.nickname)}</strong></span>
              <span class="tabular" style="font-weight:800">${p.equity_pct.toFixed(1)}%</span>
              <span class="rank-chip-badge tone-${rec.tone || "muted"}">${esc(rec.label || "")}</span>
            </div>
          `;
        })
        .join("");
    } else {
      strip.classList.add("hidden");
      strip.innerHTML = "";
    }

    // Board texture & slots
    const texPill = $("board-texture-pill");
    texPill.textContent = bInfo.texture || "Префлоп";
    texPill.className = `texture-pill ${bInfo.danger_level || "neutral"}`;

    document.querySelectorAll(".board-slot").forEach((el) => {
      const idx = Number(el.getAttribute("data-slot"));
      const code = r.board[idx] || "";
      const isPick = appState.pickTarget?.kind === "board" && appState.pickTarget.slot === idx;
      el.classList.toggle("filled", Boolean(code));
      el.classList.toggle("active-pick", isPick);
      el.innerHTML = code ? formatCardHTML(code) : `<span class="slot-plus">+</span>`;
    });

    // Dead cards
    $("dead-count").textContent = String((r.dead_cards || []).length);
    $("dead-cards-row").classList.toggle("hidden", !appState.deadRowOpen && (r.dead_cards || []).length === 0);
    $("dead-chips").innerHTML = (r.dead_cards || [])
      .map(
        (c) =>
          `<button type="button" class="dead-chip" data-remove-dead="${c}" title="Нажмите, чтобы убрать">${formatCardChipHTML(c)} ✕</button>`
      )
      .join("");

    // Opponents
    const totalOpp = (r.unknown_opponents || []).length;
    const activeOpp = r.active_unknown_opponents || 0;
    $("opp-total-display").textContent = String(totalOpp);
    $("opp-active-summary").textContent = `В игре: ${activeOpp} из ${totalOpp}`;

    const anyOppFolded = (r.unknown_opponents || []).some((o) => o.folded);
    $("reset-opp-folds-btn").classList.toggle("hidden", !anyOppFolded);

    $("opponent-chips").innerHTML = (r.unknown_opponents || [])
      .map(
        (o) => `
          <button type="button" class="opp-chip ${o.folded ? "folded" : ""}" data-opp-id="${esc(o.id)}" title="Нажмите, если оппонент сбросил карты (Пас)">
            ${esc(o.name)} ${o.folded ? "(Пас)" : ""}
          </button>
        `
      )
      .join("");

    // Pot inputs (don't clobber active focus)
    if (document.activeElement !== $("pot-input")) {
      $("pot-input").value = r.pot > 0 ? r.pot : "";
    }
    if (document.activeElement !== $("call-input")) {
      $("call-input").value = r.to_call > 0 ? r.to_call : "";
    }
    if (r.pot > 0 && r.to_call > 0) {
      const req = ((r.to_call / (r.pot + r.to_call)) * 100).toFixed(1);
      $("pot-odds-summary").textContent = `Шансы банка: ${req}%`;
    } else {
      $("pot-odds-summary").textContent = "Опционально";
    }

    // Players Grid
    renderPlayersGrid(r);

    // Tab 2 & Tab 3 updates
    renderDeepAnalysis(r);
    renderMatrixHighlight(r);

    // Refresh picker grid if open
    if (!appState.pickTarget) {
      $("card-picker-drawer").classList.add("hidden");
    } else {
      renderPickerGrid();
    }
  }

  function renderPlayersGrid(r) {
    const grid = $("players-grid");
    const pStatsMap = r.analysis?.players || {};
    const canDeleteCount = r.players.length > 1;

    grid.innerHTML = r.players
      .map((p) => {
        const st = pStatsMap[p.id];
        const hasVisibleStats = st && st.has_cards && !p.cards_hidden;
        const isLeader = Boolean(st?.is_leader && r.mode === "team");
        const rec = st?.recommendation || {
          tone: p.folded ? "muted" : "muted",
          label: p.folded ? "Сбросил карты (Пас)" : p.cards_hidden ? "Карты скрыты" : "Введите 2 карты",
          reason: p.cards_hidden
            ? "Приватный режим: карты игрока будут показаны при нажатии «Вскрытие»."
            : "Выберите 2 карты, чтобы рассчитать шансы и получить подсказку.",
        };

        const card0 = p.cards[0] || "";
        const card1 = p.cards[1] || "";
        const pick0 = appState.pickTarget?.kind === "player" && appState.pickTarget.playerId === p.id && appState.pickTarget.slot === 0;
        const pick1 = appState.pickTarget?.kind === "player" && appState.pickTarget.playerId === p.id && appState.pickTarget.slot === 1;
        const editable = p.is_self || r.mode === "team" || p.is_manual;

        const renderSlot = (code, slotIdx, isPick) => {
          if (code === "??") {
            return `<div class="card-slot player-slot hidden-back" title="Карта скрыта"></div>`;
          }
          return `
            <button type="button"
              class="card-slot player-slot ${code ? "filled" : ""} ${isPick ? "active-pick" : ""}"
              ${editable ? `data-target="player" data-player-id="${esc(p.id)}" data-slot="${slotIdx}"` : "disabled"}>
              ${code ? formatCardHTML(code) : `<span class="slot-plus">+</span>`}
            </button>
          `;
        };

        const posOptions = POSITIONS.map(
          (pos) => `<option value="${pos}" ${p.position === pos ? "selected" : ""}>${pos}</option>`
        ).join("");

        const eqVal = hasVisibleStats && !p.folded ? st.equity_pct : 0;
        const winTieText =
          hasVisibleStats && !p.folded
            ? `Победа ${st.win_pct.toFixed(1)}% · Ничья ${st.tie_pct.toFixed(1)}%`
            : p.folded
            ? "Вышел из раздачи"
            : "Ожидание карт";

        const handDesc =
          hasVisibleStats && st.current_hand
            ? st.current_hand.name
            : p.cards_hidden
            ? "Карты введены"
            : "Карты не выбраны";

        const outsLine =
          hasVisibleStats && !p.folded && st.outs && st.outs.total_outs > 0
            ? `<div class="outs-inline">${st.outs.total_outs} ${pluralRu(st.outs.total_outs, "аут", "аута", "аутов")} (${st.outs.to_river_pct.toFixed(1)}% к риверу)</div>`
            : "";

        return `
          <article class="player-card ${isLeader ? "is-leader" : ""} ${p.is_self ? "is-self" : ""} ${p.folded ? "is-folded" : ""}">
            <div class="player-card-head">
              <div class="player-ident">
                <span class="player-dot ${p.connected ? "online" : ""}" title="${p.connected ? "В сети" : p.is_manual ? "Локальный игрок" : "Не в сети"}"></span>
                <span class="player-name">${esc(p.nickname)}</span>
                ${p.is_self ? `<span class="self-tag">Вы</span>` : ""}
                ${isLeader ? `<span class="leader-tag">Лидер</span>` : ""}
              </div>
              <div class="player-controls-top">
                <select class="pos-select" data-pos-player="${esc(p.id)}" title="Позиция за столом">
                  ${posOptions}
                </select>
                ${
                  editable
                    ? `<button type="button" class="btn btn-ghost btn-xs" data-rename-player="${esc(p.id)}" title="Переименовать">✏️</button>`
                    : ""
                }
              </div>
            </div>

            <div class="player-main-row">
              <div class="player-cards-pair">
                ${renderSlot(card0, 0, pick0)}
                ${renderSlot(card1, 1, pick1)}
              </div>
              <div class="player-stats-col">
                <div class="equity-top-line">
                  <span class="equity-num">${hasVisibleStats && !p.folded ? eqVal.toFixed(1) + "%" : "—"}</span>
                  <span class="equity-sub">${winTieText}</span>
                </div>
                <div class="progress-track">
                  <div class="progress-fill" style="width: ${Math.min(100, Math.max(0, eqVal))}%"></div>
                </div>
                <div class="hand-label">${esc(handDesc)}</div>
                ${outsLine}
              </div>
            </div>

            <div class="player-rec-box tone-${rec.tone || "muted"}">
              <div class="rec-title">${esc(rec.label)}</div>
              <div class="rec-reason">${esc(rec.reason)}</div>
            </div>

            <div class="player-card-foot">
              <button type="button" class="btn btn-sm ${p.folded ? "btn-soft" : "btn-danger-soft"}" data-fold-player="${esc(p.id)}">
                ${p.folded ? "↩ Вернуть в игру" : "✖ Пас (Сбросил)"}
              </button>
              <div style="display:flex; gap:4px;">
                ${
                  editable && (card0 || card1)
                    ? `<button type="button" class="btn btn-ghost btn-xs" data-clear-player="${esc(p.id)}">Очистить карты</button>`
                    : ""
                }
                ${
                  canDeleteCount && (p.is_manual || !p.is_self)
                    ? `<button type="button" class="btn btn-ghost btn-xs" data-remove-player="${esc(p.id)}" title="Удалить игрока">🗑</button>`
                    : ""
                }
              </div>
            </div>
          </article>
        `;
      })
      .join("");
  }

  function renderDeepAnalysis(r) {
    const an = r.analysis || {};
    const bInfo = an.board_info || {};
    const tips = an.tactical_tips || {};

    $("analysis-method-badge").textContent =
      an.method === "exact"
        ? `Точный перебор (${an.trials} комб.)`
        : an.trials
        ? `Монте-Карло (${an.trials} раздач)`
        : "Ожидание карт";

    // Current analysis bullets
    const curBody = $("current-analysis-body");
    const bullets = tips.bullets || [];
    if (bullets.length === 0) {
      curBody.innerHTML = `<p class="section-sub">Введите карты игроков, чтобы получить персональный разбор стратегии.</p>`;
    } else {
      curBody.innerHTML = `
        <div class="tips-list">
          <div class="tip-item"><strong>Итог по столу:</strong> ${esc(tips.who_plays || "")}</div>
          ${bullets.map((b) => `<div class="tip-item">${esc(b)}</div>`).join("")}
        </div>
      `;
    }

    // Board threats
    const thBody = $("board-threats-body");
    const threats = bInfo.threats || [];
    const notes = bInfo.notes || [];
    thBody.innerHTML = `
      <div class="tips-list">
        <div class="tip-item ${bInfo.danger_level === "high" ? "danger" : bInfo.danger_level === "medium" ? "warn" : ""}">
          <strong>Улица: ${esc(bInfo.street_ru || "Префлоп")}</strong> — ${esc(bInfo.texture || "")}
        </div>
        ${threats.map((t) => `<div class="tip-item danger">⚠️ ${esc(t)}</div>`).join("")}
        ${notes.map((n) => `<div class="tip-item">ℹ️ ${esc(n)}</div>`).join("")}
      </div>
    `;

    // Outs breakdown
    const outsBody = $("outs-breakdown-body");
    const ranked = an.ranked_active || [];
    const street = bInfo.street;
    if (ranked.length === 0) {
      outsBody.innerHTML = `<p class="section-sub">Ауты рассчитываются автоматически на флопе и тёрне при введённых картах.</p>`;
    } else if (street !== "flop" && street !== "turn") {
      outsBody.innerHTML = `<p class="section-sub">Сейчас ${esc(bInfo.street_ru || "префлоп")}. Подробный расчёт аутов на доезд появится после открытия 3 карт флопа или тёрна.</p>`;
    } else {
      outsBody.innerHTML = `<div class="outs-grid">${ranked
        .map((p) => {
          const outs = p.outs || { total_outs: 0, draws: [] };
          return `
            <div class="outs-player-box">
              <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:6px;">
                <strong>${esc(p.nickname)}</strong>
                <span class="mini-badge">${outs.total_outs} ${pluralRu(outs.total_outs, "аут", "аута", "аутов")} (${outs.to_river_pct.toFixed(1)}%)</span>
              </div>
              ${
                outs.draws.length === 0
                  ? `<div class="section-sub">Явных дро не обнаружено (${esc(p.current_hand?.short_name || "")}).</div>`
                  : outs.draws
                      .map(
                        (d) => `
                        <div class="outs-draw-row">
                          <span>${esc(d.label)}</span>
                          <strong>${d.outs} ${pluralRu(d.outs, "карта", "карты", "карт")}</strong>
                        </div>
                        <div class="outs-cards-list">${esc((d.cards || []).join(" "))}</div>
                      `
                      )
                      .join("")
              }
            </div>
          `;
        })
        .join("")}</div>`;
    }

    // Session analysis
    const sess = r.session_analysis || {};
    $("session-verdict-text").textContent = sess.overall_verdict || "";
    $("session-recommendations").innerHTML = (sess.recommendations || [])
      .map((rec) => `<div class="tip-item">💡 ${esc(rec)}</div>`)
      .join("");

    const pStats = sess.player_stats || [];
    const wrap = $("session-stats-table-wrap");
    if (pStats.length === 0) {
      wrap.innerHTML = `<p class="section-sub">Статистика по игрокам появится после первой завершённой раздачи (нажмите «Новая раздача»).</p>`;
    } else {
      wrap.innerHTML = `
        <table class="simple-table">
          <thead>
            <tr>
              <th>Игрок</th>
              <th>Раздач</th>
              <th>Вход (VPIP)</th>
              <th>Ср. эквити</th>
              <th>Побед</th>
              <th>Стиль игры</th>
              <th>Рекомендация</th>
            </tr>
          </thead>
          <tbody>
            ${pStats
              .map(
                (s) => `
                <tr>
                  <td><strong>${esc(s.nickname)}</strong></td>
                  <td>${s.hands}</td>
                  <td>${s.vpip_pct}%</td>
                  <td>${s.avg_equity_pct}%</td>
                  <td>${s.wins} (${s.win_rate_pct}%)</td>
                  <td><span class="mini-badge">${esc(s.style)}</span></td>
                  <td>${esc(s.advice)}</td>
                </tr>
              `
              )
              .join("")}
          </tbody>
        </table>
      `;
    }

    // Hand history list
    const histEl = $("hand-history-list");
    const hist = r.hand_history || [];
    if (hist.length === 0) {
      histEl.innerHTML = `<p class="section-sub">Пока нет сохранённых раздач.</p>`;
    } else {
      histEl.innerHTML = hist
        .map((h) => {
          const boardHtml = (h.board || []).length
            ? h.board.map(formatCardChipHTML).join(" ")
            : `<span class="section-sub">Префлоп</span>`;
          const playersHtml = (h.players || [])
            .filter((hp) => hp.had_cards || hp.folded)
            .map((hp) => {
              const cardsText = hp.had_cards ? hp.cards.map(formatCardChipHTML).join("") : "—";
              return `${esc(hp.nickname)}: ${cardsText}${hp.folded ? " (пас)" : ""}`;
            })
            .join(" · ");
          return `
            <div class="history-row">
              <div>
                <strong>Раздача #${h.hand_number}</strong> · Стол: ${boardHtml}
                <div class="section-sub">${playersHtml}</div>
              </div>
              <div>
                ${
                  h.winner_name
                    ? `<span class="rank-chip-badge tone-green">Победитель: ${esc(h.winner_name)}</span>`
                    : `<span class="mini-badge">Без отметки победителя</span>`
                }
              </div>
            </div>
          `;
        })
        .join("");
    }
  }

  // Preflop matrix
  async function loadPreflopMatrix() {
    if (appState.matrixData) return;
    try {
      const res = await fetch("/api/preflop-matrix");
      const data = await res.json();
      appState.matrixData = data.matrix;
      renderPreflopMatrix();
    } catch (e) {
      console.error(e);
    }
  }

  function renderPreflopMatrix() {
    if (!appState.matrixData) return;
    const grid = $("preflop-matrix-grid");
    grid.innerHTML = appState.matrixData
      .flat()
      .map(
        (cell) => `
          <button type="button" class="m-cell t${cell.tier}" data-mcode="${cell.code}" data-mtier="${cell.tier}" data-mchen="${cell.chen}">
            ${cell.code}
          </button>
        `
      )
      .join("");
    renderMatrixHighlight(appState.room);
  }

  function renderMatrixHighlight(r) {
    if (!r || !appState.matrixData) return;
    const selfP = r.players.find((p) => p.is_self);
    const myCode = r.analysis?.players?.[selfP?.id]?.preflop?.code || null;
    document.querySelectorAll(".m-cell").forEach((el) => {
      el.classList.toggle("current-hand", Boolean(myCode && el.getAttribute("data-mcode") === myCode));
    });
  }

  // Card picker
  function openPicker(target) {
    appState.pickTarget = target;
    const drawer = $("card-picker-drawer");
    drawer.classList.remove("hidden");

    const labelEl = $("picker-target-label");
    if (target.kind === "board") {
      const names = ["Флоп 1", "Флоп 2", "Флоп 3", "Тёрн", "Ривер"];
      labelEl.textContent = `Выбор: ${names[target.slot] || "Борд"}`;
    } else if (target.kind === "player") {
      const p = appState.room?.players.find((x) => x.id === target.playerId);
      labelEl.textContent = `Выбор: ${p ? p.nickname : "Игрок"} — карта ${target.slot + 1}`;
    } else {
      labelEl.textContent = "Добавить вышедшую карту";
    }

    $("picker-clear-slot-btn").classList.toggle("hidden", target.kind === "dead");
    $("quick-card-input").value = "";
    renderPickerGrid();
    renderRoom();
  }

  function closePicker() {
    appState.pickTarget = null;
    $("card-picker-drawer").classList.add("hidden");
    renderRoom();
  }

  function getUsedCardSet() {
    const r = appState.room;
    const used = new Set();
    if (!r) return used;
    (r.board || []).forEach((c) => c && used.add(c));
    (r.dead_cards || []).forEach((c) => c && used.add(c));
    (r.players || []).forEach((p) => {
      (p.cards || []).forEach((c) => {
        if (c && c !== "??") used.add(c);
      });
    });
    return used;
  }

  function getCurrentTargetCard() {
    const r = appState.room;
    const t = appState.pickTarget;
    if (!r || !t) return "";
    if (t.kind === "board") return r.board[t.slot] || "";
    if (t.kind === "player") {
      const p = r.players.find((x) => x.id === t.playerId);
      return p ? p.cards[t.slot] || "" : "";
    }
    return "";
  }

  function renderPickerGrid() {
    const grid = $("deck-grid");
    const used = getUsedCardSet();
    const cur = getCurrentTargetCard();

    grid.innerHTML = SUITS.map((suit) => {
      const buttons = RANKS.map((rank) => {
        const code = rank + suit.code;
        const isCurrent = code === cur;
        const isUsed = used.has(code) && !isCurrent;
        return `
          <button type="button"
            class="deck-card-btn suit-${suit.code} ${isCurrent ? "is-current" : ""}"
            data-pick-card="${code}"
            ${isUsed ? "disabled" : ""}>
            <span>${displayRank(rank)}</span>
            <span>${suit.symbol}</span>
          </button>
        `;
      }).join("");
      return `<div class="deck-suit-row">${buttons}</div>`;
    }).join("");
  }

  function pickCardValue(code) {
    const t = appState.pickTarget;
    if (!t || !appState.room) return;

    if (t.kind === "player") {
      sendWS({ type: "set_card", player_id: t.playerId, slot: t.slot, card: code });
      if (t.slot === 0) {
        openPicker({ kind: "player", playerId: t.playerId, slot: 1 });
      } else {
        closePicker();
      }
    } else if (t.kind === "board") {
      sendWS({ type: "set_board_card", slot: t.slot, card: code });
      // Auto-advance through Flop (0 -> 1 -> 2), close after Flop 3, Turn, or River
      if (t.slot < 2) {
        openPicker({ kind: "board", slot: t.slot + 1 });
      } else {
        closePicker();
      }
    } else if (t.kind === "dead") {
      sendWS({ type: "toggle_dead_card", card: code });
      closePicker();
    }
  }

  // Share modal
  async function openShareModal() {
    const r = appState.room;
    if (!r) return;
    $("modal-room-code").textContent = r.room_id;
    const isLocalHost = ["localhost", "127.0.0.1"].includes(window.location.hostname);
    let primaryUrl = `${window.location.origin}/?room=${r.room_id}`;
    $("share-url-input").value = primaryUrl;
    $("share-url-label").textContent = isLocalHost
      ? "Ссылка для друзей (определяем Wi-Fi адрес...)"
      : "Публичная ссылка для друзей";
    $("share-modal").classList.remove("hidden");

    try {
      const res = await fetch("/api/network-info");
      const data = await res.json();
      const ips = data.lan_ips || [];
      const pubUrl = (data.public_url || "").replace(/\/+$/, "");
      const port = window.location.port ? `:${window.location.port}` : "";
      if (pubUrl && isLocalHost) {
        primaryUrl = `${pubUrl}/?room=${r.room_id}`;
        $("share-url-input").value = primaryUrl;
        $("share-url-label").textContent = "Публичная ссылка для друзей (через интернет)";
      }
      if (ips.length > 0) {
        if (isLocalHost && !pubUrl) {
          primaryUrl = `${window.location.protocol}//${ips[0]}${port}/?room=${r.room_id}`;
          $("share-url-input").value = primaryUrl;
          $("share-url-label").textContent = "Ссылка для друзей в вашем Wi-Fi (НЕ localhost)";
        }
        $("lan-links-box").classList.remove("hidden");
        $("lan-links-list").innerHTML = ips
          .map((ip) => {
            const lanUrl = `${window.location.protocol}//${ip}${port}/?room=${r.room_id}`;
            return `
              <div class="lan-link-row">
                <code>${esc(lanUrl)}</code>
                <button type="button" class="btn btn-outline btn-xs" data-copy-text="${esc(lanUrl)}">Копировать</button>
              </div>
            `;
          })
          .join("");
      } else {
        if (isLocalHost) {
          $("share-url-label").textContent = "Локальная ссылка (для друзей используйте туннель или хостинг)";
        }
        $("lan-links-box").classList.add("hidden");
      }
    } catch (e) {
      $("lan-links-box").classList.add("hidden");
    }
  }

  function openNewHandModal() {
    const r = appState.room;
    if (!r) return;
    const list = $("winner-options-list");
    const playerButtons = r.players
      .map(
        (p) => `
          <button type="button" class="btn btn-outline" data-finish-winner="team" data-finish-pid="${esc(p.id)}">
            🏆 Победил ${esc(p.nickname)}
          </button>
        `
      )
      .join("");

    list.innerHTML = `
      ${playerButtons}
      <button type="button" class="btn btn-danger-soft" data-finish-winner="opponent">
        🃏 Банк забрал внешний оппонент
      </button>
      <button type="button" class="btn btn-primary" data-finish-winner="unknown">
        ↻ Просто начать новую раздачу (без записи победителя)
      </button>
    `;
    $("newhand-modal").classList.remove("hidden");
  }

  // Global event wiring
  function bindEvents() {
    // Top bar
    $("leave-room-btn").addEventListener("click", leaveRoom);
    $("hdr-code-pill").addEventListener("click", openShareModal);
    $("share-modal-btn").addEventListener("click", openShareModal);
    $("new-hand-btn").addEventListener("click", openNewHandModal);

    $("toggle-deck-color-btn").addEventListener("click", () => {
      appState.deckColorMode = appState.deckColorMode === "four" ? "two" : "four";
      localStorage.setItem("pokersquad_colors", appState.deckColorMode);
      applyDeckColorMode();
    });

    $("toggle-mode-btn").addEventListener("click", () => {
      if (!appState.room) return;
      const nextMode = appState.room.mode === "team" ? "private" : "team";
      sendWS({ type: "set_mode", mode: nextMode });
    });

    $("toggle-reveal-btn").addEventListener("click", () => {
      sendWS({ type: "toggle_reveal" });
    });

    // Main Tabs
    document.querySelectorAll("[data-main-tab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = btn.getAttribute("data-main-tab");
        document.querySelectorAll("[data-main-tab]").forEach((b) => b.classList.toggle("active", b === btn));
        document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${target}`));
        if (target === "reference") loadPreflopMatrix();
      });
    });

    // Board & Table actions
    $("clear-board-btn").addEventListener("click", () => sendWS({ type: "clear_board" }));
    $("toggle-dead-btn").addEventListener("click", () => {
      appState.deadRowOpen = !appState.deadRowOpen;
      renderRoom();
    });
    $("pick-dead-btn").addEventListener("click", () => openPicker({ kind: "dead" }));
    $("clear-dead-btn").addEventListener("click", () => sendWS({ type: "clear_dead_cards" }));

    $("opp-minus-btn").addEventListener("click", () => {
      const cur = (appState.room?.unknown_opponents || []).length;
      sendWS({ type: "set_opponent_count", count: Math.max(0, cur - 1) });
    });
    $("opp-plus-btn").addEventListener("click", () => {
      const cur = (appState.room?.unknown_opponents || []).length;
      sendWS({ type: "set_opponent_count", count: Math.min(8, cur + 1) });
    });
    $("reset-opp-folds-btn").addEventListener("click", () => sendWS({ type: "reset_opponents_folds" }));

    $("pot-apply-btn").addEventListener("click", () => {
      sendWS({
        type: "set_pot_info",
        pot: Number($("pot-input").value || 0),
        to_call: Number($("call-input").value || 0),
      });
    });
    $("pot-clear-btn").addEventListener("click", () => {
      $("pot-input").value = "";
      $("call-input").value = "";
      sendWS({ type: "set_pot_info", pot: 0, to_call: 0 });
    });

    $("rotate-dealer-btn").addEventListener("click", () => sendWS({ type: "rotate_dealer" }));
    $("add-manual-player-btn").addEventListener("click", () => {
      $("manual-nickname-input").value = "";
      $("manual-player-modal").classList.remove("hidden");
      setTimeout(() => $("manual-nickname-input").focus(), 40);
    });

    $("manual-player-form").addEventListener("submit", (e) => {
      e.preventDefault();
      const nick = $("manual-nickname-input").value.trim();
      if (!nick) return;
      sendWS({ type: "add_manual_player", nickname: nick });
      $("manual-player-modal").classList.add("hidden");
    });

    $("reset-session-btn").addEventListener("click", () => {
      if (confirm("Очистить всю историю раздач и статистику текущей сессии?")) {
        sendWS({ type: "reset_session" });
      }
    });

    // Picker drawer controls
    $("picker-close-btn").addEventListener("click", closePicker);
    $("picker-clear-slot-btn").addEventListener("click", () => {
      const t = appState.pickTarget;
      if (!t) return;
      if (t.kind === "board") {
        sendWS({ type: "set_board_card", slot: t.slot, card: "" });
      } else if (t.kind === "player") {
        sendWS({ type: "set_card", player_id: t.playerId, slot: t.slot, card: "" });
      }
    });
    $("quick-card-input").addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        const code = normalizeQuickCard(e.target.value);
        if (!code) {
          showToast("Введите карту в формате As, Kd, 10h, 7c", "error");
          return;
        }
        const used = getUsedCardSet();
        if (used.has(code) && code !== getCurrentTargetCard()) {
          showToast("Эта карта уже используется за столом", "error");
          return;
        }
        pickCardValue(code);
      }
    });

    // Copy link
    $("copy-share-url-btn").addEventListener("click", () => {
      copyText($("share-url-input").value);
    });

    // Delegated clicks inside dynamic containers
    document.addEventListener("click", (e) => {
      const closeModalId = e.target.closest("[data-close-modal]")?.getAttribute("data-close-modal");
      if (closeModalId) {
        $(closeModalId).classList.add("hidden");
        return;
      }

      const slotBtn = e.target.closest("[data-target]");
      if (slotBtn) {
        const kind = slotBtn.getAttribute("data-target");
        const slot = Number(slotBtn.getAttribute("data-slot"));
        const pid = slotBtn.getAttribute("data-player-id");
        openPicker({ kind, playerId: pid, slot });
        return;
      }

      const pickCardBtn = e.target.closest("[data-pick-card]");
      if (pickCardBtn && !pickCardBtn.disabled) {
        pickCardValue(pickCardBtn.getAttribute("data-pick-card"));
        return;
      }

      const oppBtn = e.target.closest("[data-opp-id]");
      if (oppBtn) {
        sendWS({ type: "toggle_opponent_fold", opponent_id: oppBtn.getAttribute("data-opp-id") });
        return;
      }

      const deadRemove = e.target.closest("[data-remove-dead]");
      if (deadRemove) {
        sendWS({ type: "toggle_dead_card", card: deadRemove.getAttribute("data-remove-dead") });
        return;
      }

      const foldBtn = e.target.closest("[data-fold-player]");
      if (foldBtn) {
        sendWS({ type: "toggle_fold", player_id: foldBtn.getAttribute("data-fold-player") });
        return;
      }

      const clearPlayerBtn = e.target.closest("[data-clear-player]");
      if (clearPlayerBtn) {
        sendWS({ type: "clear_player_cards", player_id: clearPlayerBtn.getAttribute("data-clear-player") });
        return;
      }

      const removePlayerBtn = e.target.closest("[data-remove-player]");
      if (removePlayerBtn) {
        sendWS({ type: "remove_player", player_id: removePlayerBtn.getAttribute("data-remove-player") });
        return;
      }

      const renameBtn = e.target.closest("[data-rename-player]");
      if (renameBtn) {
        const pid = renameBtn.getAttribute("data-rename-player");
        const curPlayer = appState.room?.players.find((x) => x.id === pid);
        const newName = prompt("Введите новое имя игрока:", curPlayer?.nickname || "");
        if (newName && newName.trim()) {
          if (curPlayer?.is_self) {
            appState.nickname = newName.trim();
            localStorage.setItem("pokersquad_nick", appState.nickname);
          }
          sendWS({ type: "set_nickname", player_id: pid, nickname: newName.trim() });
        }
        return;
      }

      const finishBtn = e.target.closest("[data-finish-winner]");
      if (finishBtn) {
        const wType = finishBtn.getAttribute("data-finish-winner");
        const wPid = finishBtn.getAttribute("data-finish-pid") || null;
        sendWS({ type: "next_hand", winner_type: wType, winner_player_id: wPid });
        $("newhand-modal").classList.add("hidden");
        return;
      }

      const copyBtn = e.target.closest("[data-copy-text]");
      if (copyBtn) {
        copyText(copyBtn.getAttribute("data-copy-text"));
        return;
      }

      const matrixCell = e.target.closest("[data-mcode]");
      if (matrixCell) {
        const code = matrixCell.getAttribute("data-mcode");
        const tier = Number(matrixCell.getAttribute("data-mtier"));
        const chen = matrixCell.getAttribute("data-mchen");
        const tierNames = {
          1: "Премиум (Топ-3%) — агрессивный рейз/3-бет из любой позиции",
          2: "Сильная рука (Топ-10%) — уверенный вэлью-рейз",
          3: "Играбельная (Топ-22%) — хорошо играет в позиции и мультипотах",
          4: "Спекулятивная — дешёвый вход ради сета, стрита или флеша",
          5: "Слабая — рекомендуется фолд в большинстве позиций",
        };
        $("matrix-inspector").innerHTML = `<strong>${esc(code)}</strong> · Оценка силы Чен: <strong>${esc(chen)}</strong> · ${esc(tierNames[tier] || "")}`;
      }
    });

    // Position select change
    document.addEventListener("change", (e) => {
      const posSel = e.target.closest("[data-pos-player]");
      if (posSel) {
        sendWS({
          type: "set_position",
          player_id: posSel.getAttribute("data-pos-player"),
          position: posSel.value,
        });
      }
    });
  }

  function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(
        () => showToast("Ссылка скопирована!", "success"),
        () => fallbackCopy(text)
      );
    } else {
      fallbackCopy(text);
    }
  }

  function fallbackCopy(text) {
    const ta = document.createElement("textarea");
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
    showToast("Ссылка скопирована!", "success");
  }

  // Bootstrap
  initLobby();
  bindEvents();
})();
