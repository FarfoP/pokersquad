"""
PokerSquad Online — Real-time Multiplayer Poker Table & Equity Advisor Server.

FastAPI + WebSocket backend supporting shared online rooms, private/team modes,
live Texas Hold'em equity simulations, fold/opponent tracking, board texture,
pot odds, and session-wide strategy analytics.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import socket
import string
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from poker_engine import (
    analyze_session,
    analyze_table_situation,
    card_to_display,
    generate_preflop_matrix,
    parse_card,
)

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
DATA_DIR = BASE_DIR / "data"
ROOMS_FILE = DATA_DIR / "rooms.json"

DATA_DIR.mkdir(parents=True, exist_ok=True)
STATIC_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="PokerSquad Online", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

POSITIONS_BY_COUNT = {
    2: ["BTN", "BB"],
    3: ["BTN", "SB", "BB"],
    4: ["BTN", "SB", "BB", "CO"],
    5: ["BTN", "SB", "BB", "UTG", "CO"],
    6: ["BTN", "SB", "BB", "UTG", "MP", "CO"],
    7: ["BTN", "SB", "BB", "UTG", "UTG+1", "HJ", "CO"],
    8: ["BTN", "SB", "BB", "UTG", "UTG+1", "MP", "HJ", "CO"],
    9: ["BTN", "SB", "BB", "UTG", "UTG+1", "MP", "MP+1", "HJ", "CO"],
}

DEMO_PRESETS = {
    "flop_action": {
        "board": ["As", "Kd", "7h", "", ""],
        "unknown_opponents": 3,
        "pot": 120,
        "to_call": 40,
        "players": [
            {"nickname": "Алекс", "cards": ["Ac", "Qh"], "folded": False, "position": "BTN"},
            {"nickname": "Дима", "cards": ["Jh", "Th"], "folded": False, "position": "CO"},
            {"nickname": "Макс", "cards": ["8c", "8d"], "folded": False, "position": "BB"},
        ],
    }
}


def generate_room_code() -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    return "".join(secrets.choice(alphabet) for _ in range(6))


def sanitize_nickname(raw: str) -> str:
    cleaned = " ".join((raw or "").strip().split())
    return cleaned[:24] if cleaned else "Игрок"


def get_lan_ips() -> list[str]:
    ips: list[str] = []
    try:
        # Primary outbound interface IP
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and not ip.startswith("127."):
                ips.append(ip)
    except OSError:
        pass
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and ip not in ips:
                ips.append(ip)
    except OSError:
        pass
    return ips


class RoomState:
    def __init__(
        self,
        room_id: str,
        name: str = "Покерный стол",
        mode: str = "team",
        unknown_opponents: int = 2,
        sb: float = 5.0,
        bb: float = 10.0,
    ) -> None:
        self.room_id = room_id
        self.name = name
        self.mode = mode if mode in ("team", "private") else "team"
        self.revealed = False
        self.created_at = time.time()
        self.updated_at = time.time()
        self.sb = sb
        self.bb = bb
        self.pot = 0.0
        self.to_call = 0.0
        self.hand_number = 1
        self.dealer_index = 0
        self.board: list[str] = ["", "", "", "", ""]
        self.dead_cards: list[str] = []
        self.unknown_opponents: list[dict[str, Any]] = [
            {"id": f"opp-{i + 1}", "name": f"Оппонент {i + 1}", "folded": False}
            for i in range(max(0, min(8, unknown_opponents)))
        ]
        self.players: list[dict[str, Any]] = []
        self.hand_history: list[dict[str, Any]] = []
        self.analysis: dict[str, Any] = {}
        self.private_analyses: dict[str, dict[str, Any]] = {}
        self.session_analysis: dict[str, Any] = analyze_session([])
        self.connections: dict[str, set[WebSocket]] = {}
        self.client_acks: dict[str, int] = {}
        self.calc_seq = 0
        self.calculating = False
        self.lock = asyncio.Lock()

    def to_storage_dict(self) -> dict[str, Any]:
        return {
            "room_id": self.room_id,
            "name": self.name,
            "mode": self.mode,
            "revealed": self.revealed,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "sb": self.sb,
            "bb": self.bb,
            "pot": self.pot,
            "to_call": self.to_call,
            "hand_number": self.hand_number,
            "dealer_index": self.dealer_index,
            "board": self.board,
            "dead_cards": self.dead_cards,
            "unknown_opponents": self.unknown_opponents,
            "players": [
                {
                    "id": p["id"],
                    "nickname": p["nickname"],
                    "cards": p["cards"],
                    "folded": p["folded"],
                    "folded_preflop": p.get("folded_preflop", False),
                    "position": p["position"],
                    "is_manual": p.get("is_manual", False),
                    "is_host": p.get("is_host", False),
                }
                for p in self.players
            ],
            "hand_history": self.hand_history[-100:],
        }

    @classmethod
    def from_storage_dict(cls, data: dict[str, Any]) -> "RoomState":
        room = cls(
            room_id=data["room_id"],
            name=data.get("name", "Покерный стол"),
            mode=data.get("mode", "team"),
            unknown_opponents=0,
            sb=float(data.get("sb", 5.0)),
            bb=float(data.get("bb", 10.0)),
        )
        room.revealed = bool(data.get("revealed", False))
        room.created_at = float(data.get("created_at", time.time()))
        room.updated_at = float(data.get("updated_at", time.time()))
        room.pot = float(data.get("pot", 0.0))
        room.to_call = float(data.get("to_call", 0.0))
        room.hand_number = int(data.get("hand_number", 1))
        room.dealer_index = int(data.get("dealer_index", 0))
        board = list(data.get("board", ["", "", "", "", ""]))
        room.board = (board + ["", "", "", "", ""])[:5]
        room.dead_cards = list(data.get("dead_cards", []))
        room.unknown_opponents = list(data.get("unknown_opponents", []))
        room.players = [
            {
                "id": p["id"],
                "nickname": p["nickname"],
                "cards": (list(p.get("cards", ["", ""])) + ["", ""])[:2],
                "folded": bool(p.get("folded", False)),
                "folded_preflop": bool(p.get("folded_preflop", False)),
                "position": p.get("position", "BTN"),
                "is_manual": bool(p.get("is_manual", False)),
                "is_host": bool(p.get("is_host", False)),
                "connected": False,
            }
            for p in data.get("players", [])
        ]
        room.hand_history = list(data.get("hand_history", []))
        room.session_analysis = analyze_session(room.hand_history)
        return room

    def get_player(self, player_id: str) -> dict[str, Any] | None:
        for p in self.players:
            if p["id"] == player_id:
                return p
        return None

    def assign_default_positions(self) -> None:
        n = len(self.players)
        if n == 0:
            return
        pos_list = POSITIONS_BY_COUNT.get(min(9, max(2, n)), ["BTN", "SB", "BB", "UTG", "MP", "CO"])
        start = self.dealer_index % n
        for offset in range(n):
            idx = (start + offset) % n
            self.players[idx]["position"] = pos_list[offset] if offset < len(pos_list) else f"P{offset + 1}"

    def active_unknown_count(self) -> int:
        return sum(1 for o in self.unknown_opponents if not o.get("folded"))

    def filled_board_cards(self) -> list[str]:
        return [c for c in self.board if c]

    def find_card_owner(self, card_code: str, viewer_hide_others_id: str | None = None) -> str | None:
        if card_code in self.board:
            return "Стол (борд)"
        if card_code in self.dead_cards:
            return "Сброшенные карты"
        for p in self.players:
            if card_code in p["cards"]:
                if viewer_hide_others_id and p["id"] != viewer_hide_others_id and self.mode == "private" and not self.revealed:
                    continue
                return f"Игрок {p['nickname']}"
        return None

    def recompute_sync(self) -> None:
        """Compute table analysis synchronously (run via asyncio.to_thread)."""
        board_filled = self.filled_board_cards()
        opp_count = self.active_unknown_count()

        if self.mode == "team" or self.revealed:
            players_in = [
                {
                    "id": p["id"],
                    "nickname": p["nickname"],
                    "cards": [c for c in p["cards"] if c],
                    "folded": p["folded"],
                    "position": p["position"],
                }
                for p in self.players
            ]
            self.analysis = analyze_table_situation(
                players_input=players_in,
                board_strs=board_filled,
                dead_strs=self.dead_cards,
                unknown_opponents=opp_count,
                pot=self.pot,
                to_call=self.to_call,
                mode="team",
            )
            self.private_analyses = {}
        else:
            # Private mode: compute each player's personal equity independently
            # against (other active room players + active unknown opponents)
            other_active_room = sum(1 for p in self.players if not p["folded"])
            priv_map: dict[str, dict[str, Any]] = {}
            for p in self.players:
                others_in_room = max(0, other_active_room - (0 if p["folded"] else 1))
                total_opp = opp_count + others_in_room
                single_in = [
                    {
                        "id": p["id"],
                        "nickname": p["nickname"],
                        "cards": [c for c in p["cards"] if c],
                        "folded": p["folded"],
                        "position": p["position"],
                    }
                ]
                priv_map[p["id"]] = analyze_table_situation(
                    players_input=single_in,
                    board_strs=board_filled,
                    dead_strs=self.dead_cards,
                    unknown_opponents=total_opp,
                    pot=self.pot,
                    to_call=self.to_call,
                    mode="private",
                )
            self.private_analyses = priv_map
            # Public summary without leaking cards
            self.analysis = analyze_table_situation(
                players_input=[],
                board_strs=board_filled,
                dead_strs=self.dead_cards,
                unknown_opponents=opp_count + other_active_room,
                pot=self.pot,
                to_call=self.to_call,
                mode="private",
            )
        self.session_analysis = analyze_session(self.hand_history)

    def serialize_for_player(self, viewer_id: str | None) -> dict[str, Any]:
        hide_others = self.mode == "private" and not self.revealed
        players_view = []
        for p in self.players:
            is_self = p["id"] == viewer_id
            can_see_cards = (not hide_others) or is_self or p.get("is_manual", False)
            has_cards = bool(p["cards"][0] and p["cards"][1])
            players_view.append({
                "id": p["id"],
                "nickname": p["nickname"],
                "cards": p["cards"] if can_see_cards else (["??", "??"] if has_cards else ["", ""]),
                "cards_hidden": not can_see_cards and has_cards,
                "has_cards": has_cards,
                "folded": p["folded"],
                "position": p["position"],
                "is_manual": p.get("is_manual", False),
                "is_host": p.get("is_host", False),
                "connected": p.get("connected", False),
                "is_self": is_self,
            })

        analysis_view = self.analysis
        if hide_others and viewer_id and viewer_id in self.private_analyses:
            analysis_view = self.private_analyses[viewer_id]

        online_count = sum(1 for p in self.players if p.get("connected"))
        return {
            "room_id": self.room_id,
            "name": self.name,
            "mode": self.mode,
            "revealed": self.revealed,
            "sb": self.sb,
            "bb": self.bb,
            "pot": self.pot,
            "to_call": self.to_call,
            "hand_number": self.hand_number,
            "dealer_index": self.dealer_index,
            "board": self.board,
            "dead_cards": self.dead_cards,
            "unknown_opponents": self.unknown_opponents,
            "active_unknown_opponents": self.active_unknown_count(),
            "players": players_view,
            "online_count": online_count,
            "calculating": self.calculating,
            "analysis": analysis_view,
            "session_analysis": self.session_analysis,
            "hand_history": list(reversed(self.hand_history[-25:])),
        }


ROOMS: dict[str, RoomState] = {}


def save_rooms_to_disk() -> None:
    try:
        payload = {
            rid: room.to_storage_dict()
            for rid, room in ROOMS.items()
            if time.time() - room.updated_at < 7 * 86400
        }
        tmp = ROOMS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(ROOMS_FILE)
    except OSError:
        pass


def load_rooms_from_disk() -> None:
    if not ROOMS_FILE.exists():
        return
    try:
        raw = json.loads(ROOMS_FILE.read_text(encoding="utf-8"))
        for rid, rdata in raw.items():
            room = RoomState.from_storage_dict(rdata)
            room.recompute_sync()
            ROOMS[rid] = room
    except (OSError, ValueError, KeyError):
        pass


load_rooms_from_disk()


async def broadcast_state(room: RoomState) -> None:
    dead_ws: list[tuple[str, WebSocket]] = []
    for pid, sockets in list(room.connections.items()):
        state_payload = {
            "type": "state",
            "viewer_id": pid,
            "ack_seq": room.client_acks.get(pid, 0),
            "state": room.serialize_for_player(pid),
        }
        msg_text = json.dumps(state_payload, ensure_ascii=False)
        for ws in list(sockets):
            try:
                await ws.send_text(msg_text)
            except Exception:
                dead_ws.append((pid, ws))

    for pid, ws in dead_ws:
        if pid in room.connections:
            room.connections[pid].discard(ws)


async def recalc_and_broadcast(room: RoomState, persist: bool = False) -> None:
    room.updated_at = time.time()
    room.calc_seq += 1
    seq = room.calc_seq

    await asyncio.to_thread(room.recompute_sync)
    if seq != room.calc_seq:
        return
    if persist:
        await asyncio.to_thread(save_rooms_to_disk)

    room.calculating = False
    await broadcast_state(room)


class CreateRoomReq(BaseModel):
    name: str = Field(default="Покерный стол", max_length=40)
    nickname: str = Field(default="Хозяин стола", max_length=24)
    mode: str = Field(default="team")
    unknown_opponents: int = Field(default=3, ge=0, le=8)
    sb: float = Field(default=5.0, ge=0)
    bb: float = Field(default=10.0, ge=0)
    demo: bool = Field(default=False)


class JoinCheckReq(BaseModel):
    room_id: str
    nickname: str = Field(default="Игрок", max_length=24)


@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {"ok": True, "rooms": len(ROOMS)}


@app.get("/api/network-info")
async def network_info() -> dict[str, Any]:
    public_url = ""
    pub_file = DATA_DIR / "public_url.txt"
    if pub_file.exists():
        try:
            public_url = pub_file.read_text(encoding="utf-8").strip()
        except OSError:
            public_url = ""
    return {"lan_ips": get_lan_ips(), "public_url": public_url}


@app.get("/api/preflop-matrix")
async def get_preflop_matrix() -> dict[str, Any]:
    return {"matrix": generate_preflop_matrix()}


@app.post("/api/rooms")
async def create_room(req: CreateRoomReq) -> dict[str, Any]:
    rid = generate_room_code()
    while rid in ROOMS:
        rid = generate_room_code()

    room = RoomState(
        room_id=rid,
        name=req.name.strip() or "Покерный стол",
        mode=req.mode,
        unknown_opponents=req.unknown_opponents,
        sb=req.sb,
        bb=req.bb,
    )
    host_id = uuid.uuid4().hex[:10]
    nick = sanitize_nickname(req.nickname)

    if req.demo:
        preset = DEMO_PRESETS["flop_action"]
        room.board = list(preset["board"])
        room.pot = float(preset["pot"])
        room.to_call = float(preset["to_call"])
        room.unknown_opponents = [
            {"id": f"opp-{i + 1}", "name": f"Оппонент {i + 1}", "folded": False}
            for i in range(preset["unknown_opponents"])
        ]
        for idx, dp in enumerate(preset["players"]):
            room.players.append({
                "id": host_id if idx == 0 else uuid.uuid4().hex[:10],
                "nickname": nick if idx == 0 and nick != "Хозяин стола" else dp["nickname"],
                "cards": list(dp["cards"]),
                "folded": dp["folded"],
                "folded_preflop": False,
                "position": dp["position"],
                "is_manual": idx != 0,
                "is_host": idx == 0,
                "connected": False,
            })
    else:
        room.players.append({
            "id": host_id,
            "nickname": nick,
            "cards": ["", ""],
            "folded": False,
            "folded_preflop": False,
            "position": "BTN",
            "is_manual": False,
            "is_host": True,
            "connected": False,
        })

    room.recompute_sync()
    ROOMS[rid] = room
    save_rooms_to_disk()
    return {
        "room_id": rid,
        "player_id": host_id,
        "state": room.serialize_for_player(host_id),
    }


@app.post("/api/rooms/join")
async def join_room(req: JoinCheckReq) -> dict[str, Any]:
    rid = req.room_id.strip().upper()
    room = ROOMS.get(rid)
    if not room:
        raise HTTPException(status_code=404, detail=f"Стол {rid} не найден. Проверьте код комнаты.")
    pid = uuid.uuid4().hex[:10]
    return {"room_id": rid, "player_id": pid, "room_name": room.name, "mode": room.mode}


@app.get("/api/rooms/{room_id}")
async def get_room(room_id: str, player_id: str | None = None) -> dict[str, Any]:
    rid = room_id.strip().upper()
    room = ROOMS.get(rid)
    if not room:
        raise HTTPException(status_code=404, detail="Комната не найдена")
    return {"state": room.serialize_for_player(player_id)}


async def send_ws_error(ws: WebSocket, message: str) -> None:
    try:
        await ws.send_text(json.dumps({"type": "error", "message": message}, ensure_ascii=False))
    except Exception:
        pass


def validate_card_code(code: str) -> str:
    if not code:
        return ""
    c = parse_card(code)
    from poker_engine import card_to_str
    return card_to_str(c)


@app.websocket("/ws/{room_id}")
async def room_ws(websocket: WebSocket, room_id: str) -> None:
    rid = room_id.strip().upper()
    room = ROOMS.get(rid)
    if not room:
        await websocket.accept()
        await send_ws_error(websocket, f"Стол {rid} не найден.")
        await websocket.close(code=4004)
        return

    await websocket.accept()
    player_id = websocket.query_params.get("player_id") or uuid.uuid4().hex[:10]
    nickname = sanitize_nickname(websocket.query_params.get("nickname") or "Игрок")

    async with room.lock:
        player = room.get_player(player_id)
        if player is None:
            is_first = len(room.players) == 0
            room.players.append({
                "id": player_id,
                "nickname": nickname,
                "cards": ["", ""],
                "folded": False,
                "folded_preflop": False,
                "position": "BTN",
                "is_manual": False,
                "is_host": is_first,
                "connected": True,
            })
            if len(room.players) > 1:
                room.assign_default_positions()
        else:
            if nickname and nickname != "Игрок":
                player["nickname"] = nickname
            player["connected"] = True
            player["is_manual"] = False

        room.connections.setdefault(player_id, set()).add(websocket)
        await recalc_and_broadcast(room, persist=True)

    try:
        while True:
            raw_msg = await websocket.receive_text()
            try:
                msg = json.loads(raw_msg)
            except ValueError:
                continue

            mtype = msg.get("type")
            if mtype == "ping":
                await websocket.send_text('{"type":"pong"}')
                continue

            persist_needed = False
            async with room.lock:
                c_seq = msg.get("client_seq")
                if c_seq is not None:
                    try:
                        c_seq_int = int(c_seq)
                        if c_seq_int > room.client_acks.get(player_id, 0):
                            room.client_acks[player_id] = c_seq_int
                    except (TypeError, ValueError):
                        pass

                if mtype == "set_nickname":
                    target_id = msg.get("player_id") or player_id
                    p = room.get_player(target_id)
                    if p and (target_id == player_id or room.mode == "team" or p.get("is_manual")):
                        p["nickname"] = sanitize_nickname(msg.get("nickname", ""))
                        persist_needed = True

                elif mtype == "set_position":
                    target_id = msg.get("player_id") or player_id
                    p = room.get_player(target_id)
                    pos = str(msg.get("position", "BTN"))[:8]
                    if p:
                        p["position"] = pos

                elif mtype == "set_card":
                    target_id = msg.get("player_id") or player_id
                    slot = int(msg.get("slot", 0))
                    raw_card = str(msg.get("card", "")).strip()
                    p = room.get_player(target_id)
                    if not p or slot not in (0, 1):
                        continue
                    if target_id != player_id and room.mode == "private" and not p.get("is_manual"):
                        await send_ws_error(websocket, "В приватном режиме нельзя менять карты другого игрока.")
                        continue
                    try:
                        code = validate_card_code(raw_card)
                    except ValueError:
                        await send_ws_error(websocket, f"Некорректный формат карты: {raw_card}")
                        continue
                    if code:
                        owner = room.find_card_owner(
                            code,
                            viewer_hide_others_id=player_id if room.mode == "private" else None,
                        )
                        # Allow replacing the exact same slot
                        if owner and p["cards"][slot] != code:
                            await send_ws_error(websocket, f"Карта {card_to_display(parse_card(code))} уже занята ({owner}).")
                            continue
                    p["cards"][slot] = code

                elif mtype == "clear_player_cards":
                    target_id = msg.get("player_id") or player_id
                    p = room.get_player(target_id)
                    if p and (target_id == player_id or room.mode == "team" or p.get("is_manual")):
                        p["cards"] = ["", ""]

                elif mtype == "toggle_fold":
                    target_id = msg.get("player_id") or player_id
                    p = room.get_player(target_id)
                    if p:
                        new_folded = not p["folded"]
                        p["folded"] = new_folded
                        if new_folded and len(room.filled_board_cards()) == 0:
                            p["folded_preflop"] = True
                        elif not new_folded:
                            p["folded_preflop"] = False

                elif mtype == "add_manual_player":
                    nick = sanitize_nickname(msg.get("nickname") or f"Друг {len(room.players) + 1}")
                    new_id = uuid.uuid4().hex[:10]
                    room.players.append({
                        "id": new_id,
                        "nickname": nick,
                        "cards": ["", ""],
                        "folded": False,
                        "folded_preflop": False,
                        "position": "MP",
                        "is_manual": True,
                        "is_host": False,
                        "connected": False,
                    })
                    room.assign_default_positions()
                    persist_needed = True

                elif mtype == "remove_player":
                    target_id = msg.get("player_id")
                    if target_id and len(room.players) > 1:
                        target_p = room.get_player(target_id)
                        if target_p and (target_p.get("is_manual") or target_id != player_id):
                            room.players = [x for x in room.players if x["id"] != target_id]
                            room.assign_default_positions()
                            persist_needed = True

                elif mtype == "set_board_card":
                    slot = int(msg.get("slot", 0))
                    raw_card = str(msg.get("card", "")).strip()
                    if not (0 <= slot <= 4):
                        continue
                    try:
                        code = validate_card_code(raw_card)
                    except ValueError:
                        await send_ws_error(websocket, f"Некорректная карта: {raw_card}")
                        continue
                    if code:
                        owner = room.find_card_owner(
                            code,
                            viewer_hide_others_id=player_id if room.mode == "private" else None,
                        )
                        if owner and room.board[slot] != code:
                            await send_ws_error(websocket, f"Карта {card_to_display(parse_card(code))} уже используется ({owner}).")
                            continue
                    room.board[slot] = code

                elif mtype == "clear_board":
                    room.board = ["", "", "", "", ""]

                elif mtype == "toggle_dead_card":
                    raw_card = str(msg.get("card", "")).strip()
                    try:
                        code = validate_card_code(raw_card)
                    except ValueError:
                        continue
                    if code in room.dead_cards:
                        room.dead_cards.remove(code)
                    elif code:
                        owner = room.find_card_owner(code)
                        if owner:
                            await send_ws_error(websocket, f"Карта уже занята ({owner}).")
                            continue
                        room.dead_cards.append(code)

                elif mtype == "clear_dead_cards":
                    room.dead_cards = []

                elif mtype == "set_opponent_count":
                    cnt = max(0, min(8, int(msg.get("count", 0))))
                    cur = len(room.unknown_opponents)
                    if cnt > cur:
                        for i in range(cur, cnt):
                            room.unknown_opponents.append({
                                "id": f"opp-{i + 1}-{secrets.token_hex(2)}",
                                "name": f"Оппонент {i + 1}",
                                "folded": False,
                            })
                    elif cnt < cur:
                        room.unknown_opponents = room.unknown_opponents[:cnt]
                    persist_needed = True

                elif mtype == "toggle_opponent_fold":
                    opp_id = msg.get("opponent_id")
                    for o in room.unknown_opponents:
                        if o["id"] == opp_id:
                            o["folded"] = not o["folded"]
                            break

                elif mtype == "reset_opponents_folds":
                    for o in room.unknown_opponents:
                        o["folded"] = False

                elif mtype == "set_pot_info":
                    room.pot = max(0.0, float(msg.get("pot", 0) or 0))
                    room.to_call = max(0.0, float(msg.get("to_call", 0) or 0))

                elif mtype == "set_mode":
                    new_mode = msg.get("mode")
                    if new_mode in ("team", "private"):
                        room.mode = new_mode
                        if new_mode == "team":
                            room.revealed = False
                        persist_needed = True

                elif mtype == "toggle_reveal":
                    room.revealed = not room.revealed

                elif mtype == "next_hand":
                    winner_type = str(msg.get("winner_type", "unknown"))
                    winner_player_id = msg.get("winner_player_id")
                    has_any_cards = bool(room.filled_board_cards()) or any(
                        p["cards"][0] and p["cards"][1] for p in room.players
                    )
                    if has_any_cards:
                        analysis_players = room.analysis.get("players", {})
                        winner_name = None
                        if winner_player_id:
                            wp = room.get_player(winner_player_id)
                            if wp:
                                winner_name = wp["nickname"]
                                winner_type = "team"
                        elif winner_type == "opponent":
                            winner_name = "Внешний оппонент"

                        hand_players = []
                        for p in room.players:
                            pr = analysis_players.get(p["id"], {})
                            priv = room.private_analyses.get(p["id"], {}).get("players", {}).get(p["id"], {})
                            stats_src = pr or priv
                            hand_players.append({
                                "id": p["id"],
                                "nickname": p["nickname"],
                                "cards": list(p["cards"]),
                                "had_cards": bool(p["cards"][0] and p["cards"][1]),
                                "folded": p["folded"],
                                "folded_preflop": p.get("folded_preflop", False),
                                "equity_pct": stats_src.get("equity_pct"),
                                "preflop_tier": (stats_src.get("preflop") or {}).get("tier"),
                                "final_hand": (stats_src.get("current_hand") or {}).get("short_name"),
                            })

                        room.hand_history.append({
                            "hand_number": room.hand_number,
                            "timestamp": time.time(),
                            "board": room.filled_board_cards(),
                            "unknown_opponents": len(room.unknown_opponents),
                            "pot": room.pot,
                            "winner_type": winner_type,
                            "winner_player_id": winner_player_id,
                            "winner_name": winner_name,
                            "players": hand_players,
                        })

                    room.hand_number += 1
                    if room.players:
                        room.dealer_index = (room.dealer_index + 1) % len(room.players)
                        room.assign_default_positions()
                    room.board = ["", "", "", "", ""]
                    room.dead_cards = []
                    room.pot = 0.0
                    room.to_call = 0.0
                    room.revealed = False
                    for p in room.players:
                        p["cards"] = ["", ""]
                        p["folded"] = False
                        p["folded_preflop"] = False
                    for o in room.unknown_opponents:
                        o["folded"] = False
                    persist_needed = True

                elif mtype == "reset_session":
                    room.hand_history = []
                    room.hand_number = 1
                    persist_needed = True

                elif mtype == "rotate_dealer":
                    if room.players:
                        room.dealer_index = (room.dealer_index + 1) % len(room.players)
                        room.assign_default_positions()

                await recalc_and_broadcast(room, persist=persist_needed)

    except WebSocketDisconnect:
        pass
    finally:
        async with room.lock:
            if player_id in room.connections:
                room.connections[player_id].discard(websocket)
                if not room.connections[player_id]:
                    del room.connections[player_id]
                    p = room.get_player(player_id)
                    if p:
                        p["connected"] = False
            await recalc_and_broadcast(room, persist=False)


# Mount static files and serve index.html at /
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


if __name__ == "__main__":
    import threading
    import urllib.request
    import webbrowser
    import uvicorn

    def _is_port_free(port_num: int) -> bool:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.3)
            return s.connect_ex(("127.0.0.1", port_num)) != 0

    def _is_pokersquad_running(port_num: int) -> bool:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port_num}/api/health", timeout=0.6) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                return bool(data.get("ok"))
        except Exception:
            return False

    env_port = os.environ.get("PORT")
    no_browser = os.environ.get("POKER_NO_BROWSER") == "1"
    if env_port:
        uvicorn.run("server:app", host="0.0.0.0", port=int(env_port), reload=False)
    else:
        chosen_port = 8000
        if not _is_port_free(chosen_port):
            if _is_pokersquad_running(chosen_port):
                url = f"http://localhost:{chosen_port}"
                print(f"\n[PokerSquad] Сервер уже запущен на {url}")
                for ip in get_lan_ips():
                    print(f"[PokerSquad] Адрес для друзей по Wi-Fi: http://{ip}:{chosen_port}")
                if not no_browser:
                    print("[PokerSquad] Открываю сайт в браузере...")
                    webbrowser.open(url)
                raise SystemExit(0)
            # Occupied by another app: find next free port
            for candidate in range(8001, 8025):
                if _is_port_free(candidate):
                    chosen_port = candidate
                    break

        local_url = f"http://localhost:{chosen_port}"
        print(f"\n[PokerSquad] Запуск сервера: {local_url}")
        for ip in get_lan_ips():
            print(f"[PokerSquad] Ссылка для друзей по Wi-Fi: http://{ip}:{chosen_port}")
        print("[PokerSquad] Не закрывайте это окно, пока играете.\n")

        if not no_browser:
            threading.Timer(1.1, lambda: webbrowser.open(local_url)).start()

        uvicorn.run("server:app", host="0.0.0.0", port=chosen_port, reload=False)
