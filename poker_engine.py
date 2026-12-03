"""
Texas Hold'em Poker Equity, Hand Evaluation, Outs, and Strategy Engine.

Pure Python bitmask-accelerated 5/6/7-card hand evaluator, exact/Monte Carlo
multi-player equity simulator (supporting known friends' hands, dead cards, and
variable unknown opponents), draw/outs analyzer, board texture classifier, and
session-wide strategy advisor.
"""

from __future__ import annotations

import itertools
import math
import random
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any

RANKS = "23456789TJQKA"
SUITS = "shdc"

RANK_NAMES_RU = {
    0: "Двойка",
    1: "Тройка",
    2: "Четвёрка",
    3: "Пятёрка",
    4: "Шестёрка",
    5: "Семёрка",
    6: "Восьмёрка",
    7: "Девятка",
    8: "Десятка",
    9: "Валет",
    10: "Дама",
    11: "Король",
    12: "Туз",
}

RANK_PLURAL_RU = {
    0: "Двоек",
    1: "Троек",
    2: "Четвёрок",
    3: "Пятёрок",
    4: "Шестёрок",
    5: "Семёрок",
    6: "Восьмёрок",
    7: "Девяток",
    8: "Десяток",
    9: "Вальтов",
    10: "Дам",
    11: "Королей",
    12: "Тузов",
}

RANK_GENITIVE_RU = {
    0: "Двойки",
    1: "Тройки",
    2: "Четвёрки",
    3: "Пятёрки",
    4: "Шестёрки",
    5: "Семёрки",
    6: "Восьмёрки",
    7: "Девятки",
    8: "Десятки",
    9: "Вальта",
    10: "Дамы",
    11: "Короля",
    12: "Туза",
}

SUIT_SYMBOLS = {0: "♠", 1: "♥", 2: "♦", 3: "♣"}
SUIT_NAMES_RU = {0: "пики", 1: "червы", 2: "бубны", 3: "трефы"}

CATEGORY_NAMES_RU = {
    8: "Стрит-флеш",
    7: "Каре",
    6: "Фулл-хаус",
    5: "Флеш",
    4: "Стрит",
    3: "Сет / Тройка",
    2: "Две пары",
    1: "Пара",
    0: "Старшая карта",
}

# Precomputed lookup tables over 13-bit rank masks (0..8191)
_MASK_SIZE = 1 << 13
POPCOUNT = [0] * _MASK_SIZE
HIGH_BIT = [-1] * _MASK_SIZE
STRAIGHT_HIGH = [0] * _MASK_SIZE
TOP5 = [0] * _MASK_SIZE
TOP3 = [0] * _MASK_SIZE
TOP2 = [0] * _MASK_SIZE


def _init_tables() -> None:
    straight_masks = [
        (0b1000000001111, 3),   # A-2-3-4-5 wheel (high = 5 -> rank 3)
        (0b0000000011111, 4),   # 2-3-4-5-6
        (0b0000000111110, 5),
        (0b0000001111100, 6),
        (0b0000011111000, 7),
        (0b0000111110000, 8),
        (0b0001111100000, 9),
        (0b0011111000000, 10),
        (0b0111110000000, 11),
        (0b1111100000000, 12),  # T-J-Q-K-A broadway
    ]
    for mask in range(_MASK_SIZE):
        POPCOUNT[mask] = mask.bit_count()
        bits = [r for r in range(12, -1, -1) if (mask >> r) & 1]
        if bits:
            HIGH_BIT[mask] = bits[0]
        # Top k ranks packed 4 bits per rank
        v5 = 0
        for r in bits[:5]:
            v5 = (v5 << 4) | r
        TOP5[mask] = v5

        v3 = 0
        for r in bits[:3]:
            v3 = (v3 << 4) | r
        TOP3[mask] = v3

        v2 = 0
        for r in bits[:2]:
            v2 = (v2 << 4) | r
        TOP2[mask] = v2

        best_s = 0
        for smask, shigh in straight_masks:
            if (mask & smask) == smask and shigh > best_s:
                best_s = shigh
        STRAIGHT_HIGH[mask] = best_s


_init_tables()

CARD_RANK_BIT = [1 << (c >> 2) for c in range(52)]
CARD_SUIT = [c & 3 for c in range(52)]


def plural_ru(n: int, one: str, few: str, many: str) -> str:
    """Select Russian plural form for integer n."""
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not (12 <= n % 100 <= 14):
        return few
    return many


def parse_card(code: str) -> int:
    """Convert card code like 'As', 'Th', '2c' into integer 0..51."""
    if not isinstance(code, str) or len(code) != 2:
        raise ValueError(f"Invalid card code: {code!r}")
    r_ch = code[0].upper()
    s_ch = code[1].lower()
    r = RANKS.find(r_ch)
    s = SUITS.find(s_ch)
    if r == -1 or s == -1:
        raise ValueError(f"Invalid card code: {code!r}")
    return (r << 2) | s


def card_to_str(card: int) -> str:
    """Convert integer 0..51 to 'As', 'Th', etc."""
    return RANKS[card >> 2] + SUITS[card & 3]


def card_to_display(card: int) -> str:
    """Human-readable rank+suit symbol like 'A♠' or '10♥'."""
    r = RANKS[card >> 2]
    r_disp = "10" if r == "T" else r
    return f"{r_disp}{SUIT_SYMBOLS[card & 3]}"


def evaluate_cards(cards: list[int] | tuple[int, ...]) -> int:
    """
    Evaluate 5, 6, or 7 cards into a strictly ordered 24-bit integer score.
    Higher score always beats lower score; equal scores mean an exact tie.
    """
    s0 = s1 = s2 = s3 = 0
    m1 = m2 = m3 = m4 = 0
    for c in cards:
        rb = 1 << (c >> 2)
        suit = c & 3
        if suit == 0:
            s0 |= rb
        elif suit == 1:
            s1 |= rb
        elif suit == 2:
            s2 |= rb
        else:
            s3 |= rb
        m4 |= m3 & rb
        m3 |= m2 & rb
        m2 |= m1 & rb
        m1 |= rb

    flush_mask = 0
    if POPCOUNT[s0] >= 5:
        flush_mask = s0
    elif POPCOUNT[s1] >= 5:
        flush_mask = s1
    elif POPCOUNT[s2] >= 5:
        flush_mask = s2
    elif POPCOUNT[s3] >= 5:
        flush_mask = s3

    if flush_mask:
        sh = STRAIGHT_HIGH[flush_mask]
        if sh:
            return (8 << 20) | sh

    if m4:
        q = HIGH_BIT[m4]
        k = HIGH_BIT[m1 ^ (1 << q)]
        return (7 << 20) | (q << 4) | (k if k >= 0 else 0)

    if m3:
        t = HIGH_BIT[m3]
        rem_pair = m2 ^ (1 << t)
        if rem_pair:
            p = HIGH_BIT[rem_pair]
            return (6 << 20) | (t << 4) | p

    if flush_mask:
        return (5 << 20) | TOP5[flush_mask]

    sh_all = STRAIGHT_HIGH[m1]
    if sh_all:
        return (4 << 20) | sh_all

    if m3:
        t = HIGH_BIT[m3]
        return (3 << 20) | (t << 8) | TOP2[m1 ^ (1 << t)]

    if m2:
        p1 = HIGH_BIT[m2]
        b1 = 1 << p1
        rem2 = m2 ^ b1
        if rem2:
            p2 = HIGH_BIT[rem2]
            k = HIGH_BIT[m1 ^ b1 ^ (1 << p2)]
            return (2 << 20) | (p1 << 8) | (p2 << 4) | (k if k >= 0 else 0)
        return (1 << 20) | (p1 << 12) | TOP3[m1 ^ b1]

    return TOP5[m1]


def describe_evaluated_hand(cards: list[int]) -> dict[str, Any]:
    """Return structured Russian description of current hand (2, 5, 6, or 7 cards)."""
    if len(cards) == 2:
        c0, c1 = cards[0], cards[1]
        r0, r1 = c0 >> 2, c1 >> 2
        s0, s1 = c0 & 3, c1 & 3
        hi, lo = (r0, r1) if r0 >= r1 else (r1, r0)
        if r0 == r1:
            return {
                "category": 1,
                "score": (1 << 20) | (hi << 12),
                "name": f"Карманная пара {RANK_PLURAL_RU[hi]}",
                "short_name": f"Пара {RANK_PLURAL_RU[hi]}",
            }
        suited_str = "одномастные" if s0 == s1 else "разномастные"
        return {
            "category": 0,
            "score": (hi << 4) | lo,
            "name": f"Старшая карта {RANK_NAMES_RU[hi]} ({suited_str})",
            "short_name": f"Старшая {RANK_NAMES_RU[hi]}",
        }

    if len(cards) < 5:
        # Partial flop (3 or 4 cards total): describe hole cards + partial board cleanly
        if len(cards) >= 2:
            base = describe_evaluated_hand(cards[:2])
            return {
                "category": base["category"],
                "score": base["score"],
                "name": f"{base['short_name']} (ожидание флопа)",
                "short_name": base["short_name"],
            }
        return {"category": -1, "score": 0, "name": "Недостаточно карт", "short_name": "—"}

    score = evaluate_cards(cards)
    cat = score >> 20
    payload = score & 0xFFFFF

    if cat == 8:
        sh = payload
        name = "Роял-флеш!" if sh == 12 else f"Стрит-флеш до {RANK_GENITIVE_RU[sh]}"
        short = "Роял-флеш" if sh == 12 else "Стрит-флеш"
    elif cat == 7:
        q = (payload >> 4) & 0xF
        name = f"Каре {RANK_PLURAL_RU[q]}"
        short = f"Каре {RANK_PLURAL_RU[q]}"
    elif cat == 6:
        t = (payload >> 4) & 0xF
        p = payload & 0xF
        name = f"Фулл-хаус: {RANK_PLURAL_RU[t]} на {RANK_PLURAL_RU[p]}"
        short = "Фулл-хаус"
    elif cat == 5:
        hi = (payload >> 16) & 0xF
        name = f"Флеш (старшая {RANK_NAMES_RU[hi]})"
        short = f"Флеш ({RANK_NAMES_RU[hi]})"
    elif cat == 4:
        sh = payload
        name = f"Стрит до {RANK_GENITIVE_RU[sh]}"
        short = f"Стрит до {RANK_GENITIVE_RU[sh]}"
    elif cat == 3:
        t = (payload >> 8) & 0xF
        name = f"Тройка / Сет {RANK_PLURAL_RU[t]}"
        short = f"Тройка {RANK_PLURAL_RU[t]}"
    elif cat == 2:
        p1 = (payload >> 8) & 0xF
        p2 = (payload >> 4) & 0xF
        name = f"Две пары: {RANK_PLURAL_RU[p1]} и {RANK_PLURAL_RU[p2]}"
        short = f"Две пары ({RANKS[p1]}{RANKS[p2]})"
    elif cat == 1:
        p1 = (payload >> 12) & 0xF
        name = f"Пара {RANK_PLURAL_RU[p1]}"
        short = f"Пара {RANK_PLURAL_RU[p1]}"
    else:
        hi = (payload >> 16) & 0xF
        name = f"Старшая карта {RANK_NAMES_RU[hi]}"
        short = f"Кикер {RANK_NAMES_RU[hi]}"

    return {
        "category": cat,
        "score": score,
        "name": name,
        "short_name": short,
    }


def classify_preflop_hand(c0: int, c1: int) -> dict[str, Any]:
    """Classify a 2-card starting hand using Chen formula + Sklansky-style tiering."""
    r0, r1 = c0 >> 2, c1 >> 2
    s0, s1 = c0 & 3, c1 & 3
    hi, lo = (r0, r1) if r0 >= r1 else (r1, r0)
    suited = s0 == s1
    paired = hi == lo
    gap = hi - lo - 1 if not paired else 0

    code = f"{RANKS[hi]}{RANKS[lo]}" + ("" if paired else ("s" if suited else "o"))

    # Chen base score
    chen_base = {12: 10, 11: 8, 10: 7, 9: 6}
    score = float(chen_base.get(hi, (hi + 2) / 2.0))
    if paired:
        score = max(5.0, score * 2.0)
        if hi == 3:  # 55
            score += 1.0
    if suited and not paired:
        score += 2.0
    if not paired:
        if gap == 1:
            score -= 1.0
        elif gap == 2:
            score -= 2.0
        elif gap == 3:
            score -= 4.0
        elif gap >= 4:
            score -= 5.0
        if hi < 10 and gap <= 1:  # Q high or lower connected
            score += 1.0

    # Tier classification (1..5)
    premium_set = {"AA", "KK", "QQ", "JJ", "AKs", "AKo"}
    strong_set = {"TT", "99", "AQs", "AJs", "KQs", "AQo", "ATs", "KJs"}
    playable_set = {
        "88", "77", "66", "AJo", "KQo", "QJs", "JTs", "T9s", "98s", "87s",
        "KTs", "QTs", "A9s", "A8s", "A7s", "A6s", "A5s", "A4s", "A3s", "A2s",
        "KJo", "QJo",
    }
    speculative_set = {
        "55", "44", "33", "22", "76s", "65s", "54s", "J9s", "T8s", "97s",
        "K9s", "Q9s", "ATo", "KTo", "QTo", "JTo", "K8s", "K7s",
    }

    if code in premium_set:
        tier = 1
        tier_label = "Премиум (Топ-3%)"
        advice = "Монстр-рука. Играйте агрессивным рейзом и 3-бетом в любой позиции."
    elif code in strong_set:
        tier = 2
        tier_label = "Сильная рука (Топ-10%)"
        advice = "Отличная рука для вэлью-рейза; уверенно выдерживает сопротивление."
    elif code in playable_set:
        tier = 3
        tier_label = "Играбельная (Топ-22%)"
        advice = "Хорошо играется в позиции (CO/BTN) или в мультипоте с имплайд-оддсами."
    elif code in speculative_set:
        tier = 4
        tier_label = "Спекулятивная"
        advice = "Заходите дёшево (лимп/колл в позиции) ради сета, стрита или флеша; сбрасывайте на крупный 3-бет."
    else:
        tier = 5
        tier_label = "Слабая / Мусорная"
        advice = "В большинстве ситуаций лучше сбросить (Фолд), чтобы не терять фишки на дистанции."

    return {
        "code": code,
        "chen_score": round(score, 1),
        "tier": tier,
        "tier_label": tier_label,
        "preflop_advice": advice,
        "suited": suited,
        "paired": paired,
    }


def analyze_board(board: list[int]) -> dict[str, Any]:
    """Analyze flop/turn/river texture and possible opponent threats."""
    n = len(board)
    if n == 0:
        return {
            "street": "preflop",
            "street_ru": "Префлоп",
            "texture": "Карты ещё не выложены",
            "danger_level": "neutral",
            "flush_status": "none",
            "straight_status": "none",
            "paired_status": "none",
            "threats": [],
            "notes": ["Оценивайте силу стартовых рук и позицию за столом."],
        }

    street_map = {
        1: ("flop_partial", "Флоп (1/3)"),
        2: ("flop_partial", "Флоп (2/3)"),
        3: ("flop", "Флоп"),
        4: ("turn", "Тёрн"),
        5: ("river", "Ривер"),
    }
    street, street_ru = street_map.get(n, ("postflop", "Постфлоп"))

    suit_counts = [0, 0, 0, 0]
    rank_counts: dict[int, int] = {}
    ranks = []
    for c in board:
        r = c >> 2
        s = c & 3
        suit_counts[s] += 1
        rank_counts[r] = rank_counts.get(r, 0) + 1
        ranks.append(r)

    max_suit = max(suit_counts)
    max_suit_idx = suit_counts.index(max_suit)
    max_rank_mult = max(rank_counts.values())
    pair_ranks = [r for r, cnt in rank_counts.items() if cnt >= 2]
    unique_ranks = sorted(set(ranks))

    threats: list[str] = []
    notes: list[str] = []
    danger_points = 0

    # Flush danger
    if max_suit >= 3:
        flush_status = "flush_possible"
        suit_word = SUIT_NAMES_RU[max_suit_idx]
        if max_suit >= 4:
            threats.append(f"На столе {max_suit} карты одной масти ({suit_word}) — флеш есть почти у любого владельца этой масти")
            danger_points += 3
        else:
            threats.append(f"На столе 3 карты масти {suit_word} — возможен готовый флеш")
            danger_points += 2
    elif max_suit == 2:
        flush_status = "flush_draw"
        notes.append("Есть флеш-дро (2 карты одной масти) — защищайте готовые руки ставками.")
        danger_points += 1
    else:
        flush_status = "rainbow"
        notes.append("Разномастный стол (Радуга) — флеш невозможен.")

    # Straight connectivity (check windows of 5 consecutive ranks, including A-2-3-4-5)
    rank_set = set(unique_ranks)
    if 12 in rank_set:
        rank_set_wheel = rank_set | {-1}
    else:
        rank_set_wheel = rank_set

    max_in_window = 0
    for start in range(-1, 9):
        cnt = sum(1 for r in range(start, start + 5) if r in rank_set_wheel)
        if cnt > max_in_window:
            max_in_window = cnt

    if max_in_window >= 4:
        straight_status = "very_connected"
        threats.append("Очень связанный борд (4 карты к стриту) — любая одна карта у оппонента может закрывать стрит")
        danger_points += 3
    elif max_in_window == 3:
        straight_status = "connected"
        threats.append("Связанный борд — возможен готовый стрит или сильные стрит-дро")
        danger_points += 2
    elif max_in_window == 2:
        straight_status = "mild"
        danger_points += 1
    else:
        straight_status = "dry"
        notes.append("Разрозненный борд — стрит-дро практически отсутствуют.")

    # Pairing
    if max_rank_mult >= 3:
        paired_status = "trips"
        threats.append("На столе тройка (трипс) — возможны каре и старшие фулл-хаусы")
        danger_points += 2
    elif len(pair_ranks) >= 2:
        paired_status = "double_paired"
        threats.append("Двойная спарка на столе — высокий риск фулл-хауса")
        danger_points += 2
    elif max_rank_mult == 2:
        paired_status = "paired"
        threats.append(f"Спаренный стол (пара {RANK_PLURAL_RU[pair_ranks[0]]}) — возможен фулл-хаус или трипс")
        danger_points += 1
    else:
        paired_status = "unpaired"

    # High card nature
    high_cnt = sum(1 for r in ranks if r >= 8)  # T+
    if high_cnt >= 2:
        notes.append("Много высоких карт (бродвей) — хорошо подходит диапазонам префлоп-рейзеров.")
    elif max(ranks) <= 7:
        notes.append("Низкий борд — у коллирующих игроков часто бывают совпадения с коннекторами и мелкими парами.")

    if danger_points >= 4:
        texture = "Опасный / Дровяной борд"
        danger_level = "high"
    elif danger_points >= 2:
        texture = "Скоординированный борд"
        danger_level = "medium"
    else:
        texture = "Сухой / Безопасный борд"
        danger_level = "low"

    return {
        "street": street,
        "street_ru": street_ru,
        "texture": texture,
        "danger_level": danger_level,
        "flush_status": flush_status,
        "straight_status": straight_status,
        "paired_status": paired_status,
        "threats": threats,
        "notes": notes,
    }


def analyze_outs(
    hole_cards: list[int],
    board: list[int],
    remaining_deck: list[int],
) -> dict[str, Any]:
    """
    Calculate remaining outs and exact hit probabilities on Flop/Turn,
    accounting for ALL dead/friends' cards already removed from remaining_deck.
    """
    if len(hole_cards) != 2 or len(board) not in (3, 4):
        return {"total_outs": 0, "turn_or_river_pct": 0.0, "to_river_pct": 0.0, "draws": []}

    cur_cards = hole_cards + board
    cur_score = evaluate_cards(cur_cards)
    cur_cat = cur_score >> 20
    board_score = evaluate_cards(board) if len(board) == 5 else None

    rem_cnt = len(remaining_deck)
    if rem_cnt == 0:
        return {"total_outs": 0, "turn_or_river_pct": 0.0, "to_river_pct": 0.0, "draws": []}

    # Check flush draw / straight draw / set / two-pair / overcards cleanly
    # 1) Flush draw check: player uses at least 1 hole card of suit s
    hole_suits = [c & 3 for c in hole_cards]
    all_suits = [c & 3 for c in cur_cards]
    flush_outs_cards: set[int] = set()
    if cur_cat < 5:
        for s in set(hole_suits):
            if all_suits.count(s) == 4:
                flush_outs_cards.update(c for c in remaining_deck if (c & 3) == s)

    # 2) Straight draw check: cards that raise category to 4 (Straight) or 8 (SF)
    #    where player's hole cards actually participate (not pure board straight)
    straight_outs_cards: set[int] = set()
    if cur_cat < 4:
        for c in remaining_deck:
            new_cards = cur_cards + [c]
            ns = evaluate_cards(new_cards)
            nc = ns >> 20
            if nc in (4, 8):
                # Verify board alone doesn't already make a better/equal straight without hole cards
                # Wait: on flop (3 cards) board+1 = 4 cards, cannot make 5-card straight on board alone!
                # On turn (4 cards) board+1 = 5 cards, check board_alone_score:
                if len(board) == 4:
                    b_score = evaluate_cards(board + [c])
                    if ns > b_score:
                        straight_outs_cards.add(c)
                else:
                    straight_outs_cards.add(c)

    # 3) Category improvements (e.g. Set/Trips/Two Pair/Full House/Quads) caused by hole cards
    hole_ranks = {c >> 2 for c in hole_cards}
    made_improve_cards: set[int] = set()
    overcard_outs_cards: set[int] = set()
    board_max_rank = max(c >> 2 for c in board)

    for c in remaining_deck:
        cr = c >> 2
        ns = evaluate_cards(cur_cards + [c])
        nc = ns >> 20
        if nc > cur_cat and c not in flush_outs_cards and c not in straight_outs_cards:
            # Ensure the improvement actually connects with our hole cards or upgrades our pair/trips
            if cr in hole_ranks or cur_cat >= 1:
                # Ignore board-pairing cards when we just have High Card and board pairs itself
                if cur_cat == 0 and cr not in hole_ranks:
                    continue
                if cur_cat == 1 and nc == 2 and cr not in hole_ranks:
                    # Board paired and we only had one pair - that might counterfeit or help opponents too
                    continue
                made_improve_cards.add(c)
        elif cur_cat == 0 and cr in hole_ranks and cr > board_max_rank:
            # Overcard to hit top pair
            overcard_outs_cards.add(c)

    draws: list[dict[str, Any]] = []
    all_out_cards: set[int] = set()

    if flush_outs_cards:
        draws.append({
            "label": "Флеш-дро",
            "outs": len(flush_outs_cards),
            "cards": [card_to_display(c) for c in sorted(flush_outs_cards)],
        })
        all_out_cards.update(flush_outs_cards)

    pure_straight = straight_outs_cards - all_out_cards
    if pure_straight:
        label = "Двусторонний стрит-дро (OESD)" if len(pure_straight) >= 7 else "Гатшот / Стрит-дро"
        draws.append({
            "label": label,
            "outs": len(pure_straight),
            "cards": [card_to_display(c) for c in sorted(pure_straight)],
        })
        all_out_cards.update(pure_straight)

    pure_made = made_improve_cards - all_out_cards
    if pure_made:
        if cur_cat == 0:
            lbl = "Усиление в пару"
        elif cur_cat == 1:
            lbl = "Сет / Две пары"
        elif cur_cat in (2, 3):
            lbl = "Фулл-хаус / Каре"
        else:
            lbl = "Усиление комбинации"
        draws.append({
            "label": lbl,
            "outs": len(pure_made),
            "cards": [card_to_display(c) for c in sorted(pure_made)],
        })
        all_out_cards.update(pure_made)

    pure_over = overcard_outs_cards - all_out_cards
    if pure_over:
        draws.append({
            "label": "Оверкарты (топ-пара)",
            "outs": len(pure_over),
            "cards": [card_to_display(c) for c in sorted(pure_over)],
        })
        all_out_cards.update(pure_over)

    total_outs = len(all_out_cards)

    def prob_next(k: int) -> float:
        return round((k / rem_cnt) * 100.0, 1) if rem_cnt > 0 else 0.0

    def prob_two_cards(k: int) -> float:
        if rem_cnt < 2 or k <= 0:
            return prob_next(k)
        if k >= rem_cnt:
            return 100.0
        miss = ((rem_cnt - k) / rem_cnt) * ((rem_cnt - k - 1) / (rem_cnt - 1))
        return round((1.0 - miss) * 100.0, 1)

    next_pct = prob_next(total_outs)
    river_pct = prob_two_cards(total_outs) if len(board) == 3 else next_pct

    return {
        "total_outs": total_outs,
        "next_card_pct": next_pct,
        "to_river_pct": river_pct,
        "draws": draws,
    }


_EQUITY_CACHE: OrderedDict[tuple, dict[str, Any]] = OrderedDict()
_EQUITY_CACHE_MAX = 256


def calculate_equity(
    active_hands: list[list[int]],
    board: list[int],
    dead_cards: list[int],
    unknown_opponents: int,
    simulations: int = 10000,
    seed: int | None = None,
) -> dict[str, Any]:
    """
    Compute exact (when tractable) or Monte Carlo equity for all active known hands
    plus `unknown_opponents` random unknown opponent hands.

    Returns:
        {
          "players": [{"win_pct", "tie_pct", "lose_pct", "equity_pct"}],
          "opponents_win_pct": float,   # chance at least one unknown opponent wins outright
          "opponents_equity_pct": float,
          "team_win_or_tie_pct": float, # chance >=1 known player wins or shares best hand
          "team_equity_pct": float,     # sum of known players' equities (expected pot share)
          "method": "exact" | "montecarlo",
          "trials": int,
        }
    """
    num_known = len(active_hands)
    total_players = num_known + unknown_opponents
    if num_known == 0 or total_players == 0:
        return {
            "players": [],
            "opponents_win_pct": 0.0,
            "opponents_equity_pct": 0.0,
            "team_win_or_tie_pct": 0.0,
            "team_equity_pct": 0.0,
            "method": "none",
            "trials": 0,
        }

    cache_key = None
    if seed is None:
        cache_key = (
            tuple(tuple(sorted(h)) for h in active_hands),
            tuple(sorted(board)),
            tuple(sorted(dead_cards)),
            unknown_opponents,
            simulations,
        )
        cached = _EQUITY_CACHE.get(cache_key)
        if cached is not None:
            _EQUITY_CACHE.move_to_end(cache_key)
            return cached

    used: set[int] = set(board) | set(dead_cards)
    for h in active_hands:
        used.update(h)

    rem_deck = [c for c in range(52) if c not in used]
    need_board = 5 - len(board)
    need_cards = need_board + 2 * unknown_opponents

    if len(rem_deck) < need_cards:
        raise ValueError("Недостаточно карт в колоде для такого числа игроков и борда.")

    wins = [0.0] * num_known
    ties = [0.0] * num_known
    equities = [0.0] * num_known
    opp_sole_wins = 0.0
    opp_equity = 0.0
    team_best = 0.0

    # Trivial 1-player vs 0 opponents
    if num_known == 1 and unknown_opponents == 0:
        return {
            "players": [{"win_pct": 100.0, "tie_pct": 0.0, "lose_pct": 0.0, "equity_pct": 100.0}],
            "opponents_win_pct": 0.0,
            "opponents_equity_pct": 0.0,
            "team_win_or_tie_pct": 100.0,
            "team_equity_pct": 100.0,
            "method": "exact",
            "trials": 1,
        }

    eval_fn = evaluate_cards
    board_base = list(board)

    def score_trial(run_board: list[int], opp_hands_list: list[tuple[int, int]]) -> None:
        nonlocal opp_sole_wins, opp_equity, team_best
        best_score = -1
        known_scores = [0] * num_known
        for i in range(num_known):
            h = active_hands[i]
            sc = eval_fn((h[0], h[1], run_board[0], run_board[1], run_board[2], run_board[3], run_board[4]))
            known_scores[i] = sc
            if sc > best_score:
                best_score = sc

        opp_best = -1
        opp_winners = 0
        for oh in opp_hands_list:
            sc = eval_fn((oh[0], oh[1], run_board[0], run_board[1], run_board[2], run_board[3], run_board[4]))
            if sc > opp_best:
                opp_best = sc
                opp_winners = 1
            elif sc == opp_best:
                opp_winners += 1

        if opp_best > best_score:
            opp_sole_wins += 1.0
            opp_equity += 1.0
            return

        known_winners = []
        for i in range(num_known):
            if known_scores[i] == best_score:
                known_winners.append(i)

        team_best += 1.0
        if opp_best == best_score:
            total_tied = len(known_winners) + opp_winners
            share = 1.0 / total_tied
            for idx in known_winners:
                ties[idx] += 1.0
                equities[idx] += share
            opp_equity += opp_winners * share
        else:
            if len(known_winners) == 1:
                idx = known_winners[0]
                wins[idx] += 1.0
                equities[idx] += 1.0
            else:
                share = 1.0 / len(known_winners)
                for idx in known_winners:
                    ties[idx] += 1.0
                    equities[idx] += share

    # Exact enumeration cases (fast!)
    method = "montecarlo"
    trials = 0
    if unknown_opponents == 0 and need_board <= 2:
        method = "exact"
        for b_extra in itertools.combinations(rem_deck, need_board):
            trials += 1
            score_trial(board_base + list(b_extra), [])
    elif unknown_opponents == 1 and need_board == 0:
        method = "exact"
        for opp in itertools.combinations(rem_deck, 2):
            trials += 1
            score_trial(board_base, [opp])
    elif unknown_opponents == 1 and need_board == 1:
        # C(45, 1) * C(44, 2) ~= 42,570 - keep Monte Carlo for sub-200ms responsiveness,
        # OR exact if rem_deck <= 26
        method = "montecarlo"

    if method == "montecarlo":
        rng = random.Random(seed) if seed is not None else random
        trials = simulations
        sample = rng.sample
        for _ in range(trials):
            drawn = sample(rem_deck, need_cards)
            run_board = board_base + drawn[:need_board] if need_board else board_base
            opp_hands = []
            idx = need_board
            for _o in range(unknown_opponents):
                opp_hands.append((drawn[idx], drawn[idx + 1]))
                idx += 2
            score_trial(run_board, opp_hands)

    players_out = []
    for i in range(num_known):
        w = round((wins[i] / trials) * 100.0, 1)
        t = round((ties[i] / trials) * 100.0, 1)
        eq = round((equities[i] / trials) * 100.0, 1)
        lose = round(max(0.0, 100.0 - w - t), 1)
        players_out.append({
            "win_pct": w,
            "tie_pct": t,
            "lose_pct": lose,
            "equity_pct": eq,
        })

    result = {
        "players": players_out,
        "opponents_win_pct": round((opp_sole_wins / trials) * 100.0, 1),
        "opponents_equity_pct": round((opp_equity / trials) * 100.0, 1),
        "team_win_or_tie_pct": round((team_best / trials) * 100.0, 1),
        "team_equity_pct": round((sum(equities) / trials) * 100.0, 1),
        "method": method,
        "trials": trials,
    }
    if cache_key is not None:
        _EQUITY_CACHE[cache_key] = result
        if len(_EQUITY_CACHE) > _EQUITY_CACHE_MAX:
            _EQUITY_CACHE.popitem(last=False)
    return result


def analyze_pot_odds(pot: float, to_call: float, equity_pct: float) -> dict[str, Any] | None:
    """Compute required equity, pot odds %, and EV of calling."""
    if pot < 0 or to_call <= 0:
        return None
    total_pot = pot + to_call
    req_pct = (to_call / total_pot) * 100.0
    ev = (equity_pct / 100.0) * total_pot - to_call
    edge = equity_pct - req_pct
    return {
        "pot": round(pot, 2),
        "to_call": round(to_call, 2),
        "required_equity_pct": round(req_pct, 1),
        "ev": round(ev, 2),
        "edge_pct": round(edge, 1),
        "profitable": ev >= 0,
    }


def recommend_player_action(
    equity_pct: float,
    total_active_players: int,
    is_leader: bool,
    leader_equity: float,
    street: str,
    outs_info: dict[str, Any],
    board_info: dict[str, Any],
    pot_odds: dict[str, Any] | None,
    hand_cat: int,
    preflop_info: dict[str, Any] | None,
) -> dict[str, str]:
    """Produce a concrete, actionable Russian recommendation for an active player."""
    fair_share = 100.0 / max(1, total_active_players)
    edge_ratio = equity_pct / fair_share if fair_share > 0 else 1.0
    outs_count = outs_info.get("total_outs", 0)
    to_river_pct = outs_info.get("to_river_pct", 0.0)

    # If pot/bet are entered, factor exact pot odds
    if pot_odds is not None:
        if edge_ratio >= 1.45 and equity_pct >= 32.0:
            return {
                "code": "raise",
                "label": "Рейз / Вэлью-бет",
                "tone": "green",
                "reason": (
                    f"Сильный перевес ({equity_pct:.1f}% при шансах банка {pot_odds['required_equity_pct']:.1f}%, "
                    f"EV колла +{pot_odds['ev']}). Добирайте и выбивайте дро."
                ),
            }
        if pot_odds["profitable"]:
            if not is_leader and leader_equity - equity_pct >= 18.0 and total_active_players >= 3:
                return {
                    "code": "call_caution",
                    "label": "Колл / Не перебивать",
                    "tone": "blue",
                    "reason": (
                        f"Математика колла плюсовая ({equity_pct:.1f}% ≥ {pot_odds['required_equity_pct']:.1f}%), "
                        "но среди друзей есть рука сильнее — не разгоняйте банк рейзом."
                    ),
                }
            return {
                "code": "call",
                "label": "Колл (по шансам)",
                "tone": "blue",
                "reason": (
                    f"Выгодный колл: ваши {equity_pct:.1f}% выше требуемых {pot_odds['required_equity_pct']:.1f}% "
                    f"(EV +{pot_odds['ev']})."
                ),
            }
        if outs_count >= 8 and street in ("flop", "turn") and pot_odds["edge_pct"] >= -6.0:
            return {
                "code": "call_draw",
                "label": "Колл по имплайд-оддсам",
                "tone": "amber",
                "reason": (
                    f"Прямых шансов чуть не хватает ({equity_pct:.1f}% < {pot_odds['required_equity_pct']:.1f}%), "
                    f"но у вас {outs_count} аутов ({to_river_pct:.1f}% на доезд) — можно коллировать при глубоких стеках."
                ),
            }
        return {
            "code": "fold",
            "label": "Фолд (сбросить)",
            "tone": "red",
            "reason": (
                f"Невыгодно коллировать: нужно {pot_odds['required_equity_pct']:.1f}%, а у вас {equity_pct:.1f}% "
                f"(EV {pot_odds['ev']})."
            ),
        }

    # No explicit bet entered: use equity vs fair share + hand strength + leader status
    if edge_ratio >= 1.55 or (total_active_players == 2 and equity_pct >= 58.0):
        size_hint = "2/3–3/4 банка" if board_info.get("danger_level") == "high" else "1/2–2/3 банка"
        return {
            "code": "raise",
            "label": "Играть / Рейз",
            "tone": "green",
            "reason": (
                f"Явный фаворит ({equity_pct:.1f}% при средней доле {fair_share:.1f}%). "
                + (f"На {street == 'preflop' and 'префлопе открывайте рейзом' or f'постфлопе ставьте {size_hint}'}.")
            ),
        }

    if edge_ratio >= 1.08 or (total_active_players == 2 and equity_pct >= 46.0):
        if not is_leader and leader_equity - equity_pct >= 15.0:
            return {
                "code": "call_caution",
                "label": "Колл / Чек",
                "tone": "blue",
                "reason": (
                    f"Хорошие шансы ({equity_pct:.1f}%), но у напарника за столом позиция сильнее — играйте коллом без лишней агрессии."
                ),
            }
        return {
            "code": "call",
            "label": "Играть (Колл / Бет)",
            "tone": "blue",
            "reason": f"Выше средней доли стола ({equity_pct:.1f}% против {fair_share:.1f}%). Продолжайте игру.",
        }

    if outs_count >= 8 and street in ("flop", "turn"):
        return {
            "code": "call_draw",
            "label": "Чек / Колл (Дро)",
            "tone": "amber",
            "reason": f"Сильное дро: {outs_count} аутов ({to_river_pct:.1f}% до ривера). Продолжайте за невысокую цену.",
        }

    if street == "preflop" and preflop_info and preflop_info["tier"] <= 3 and edge_ratio >= 0.85:
        return {
            "code": "call_caution",
            "label": "Колл в позиции",
            "tone": "amber",
            "reason": f"{preflop_info['tier_label']}: можно зайти дешёвым коллом, но сбрасывайте на крупный рейз.",
        }

    if edge_ratio >= 0.85 and hand_cat >= 1:
        return {
            "code": "call_caution",
            "label": "Осторожно / Чек",
            "tone": "amber",
            "reason": (
                f"Пограничная ситуация ({equity_pct:.1f}% при доле {fair_share:.1f}%). Не вкладывайте лишние фишки без доезда."
            ),
        }

    return {
        "code": "fold",
        "label": "Фолд (лучше пас)",
        "tone": "red",
        "reason": (
            f"Шанс на победу слишком мал ({equity_pct:.1f}% при доле стола {fair_share:.1f}%). "
            "Не раздувайте банк — уступите руку или сбросьте."
        ),
    }


def analyze_table_situation(
    players_input: list[dict[str, Any]],
    board_strs: list[str],
    dead_strs: list[str],
    unknown_opponents: int,
    pot: float = 0.0,
    to_call: float = 0.0,
    mode: str = "team",
) -> dict[str, Any]:
    """
    Main orchestrator: evaluates board, deck integrity, equity, outs, and
    team/individual strategic advice for the entire table.

    players_input items:
      {"id", "nickname", "cards": ["As", "Kd"], "folded": bool, "position": str}
    """
    board = [parse_card(s) for s in board_strs if s]
    extra_dead = [parse_card(s) for s in dead_strs if s]
    board_info = analyze_board(board)

    used_cards: set[int] = set(board) | set(extra_dead)
    active_players: list[dict[str, Any]] = []
    folded_known_cards: list[int] = []
    waiting_players: list[dict[str, Any]] = []

    for p in players_input:
        raw_cards = p.get("cards") or []
        parsed_cards: list[int] = []
        valid = len(raw_cards) == 2
        if valid:
            try:
                parsed_cards = [parse_card(c) for c in raw_cards]
                if parsed_cards[0] == parsed_cards[1]:
                    valid = False
            except ValueError:
                valid = False

        if valid and any(c in used_cards for c in parsed_cards):
            valid = False

        if valid:
            used_cards.update(parsed_cards)

        if p.get("folded"):
            if valid:
                folded_known_cards.extend(parsed_cards)
            waiting_players.append({**p, "parsed_cards": parsed_cards, "has_cards": valid})
        elif valid:
            active_players.append({**p, "parsed_cards": parsed_cards, "has_cards": True})
        else:
            waiting_players.append({**p, "parsed_cards": [], "has_cards": False})

    all_dead = list(extra_dead) + folded_known_cards
    all_used = set(board) | set(all_dead)
    for ap in active_players:
        all_used.update(ap["parsed_cards"])
    remaining_deck = [c for c in range(52) if c not in all_used]

    active_hands = [ap["parsed_cards"] for ap in active_players]
    eq_res = calculate_equity(
        active_hands=active_hands,
        board=board,
        dead_cards=all_dead,
        unknown_opponents=unknown_opponents,
        simulations=3500,
    )

    total_active = len(active_players) + unknown_opponents
    leader_id: str | None = None
    leader_equity = 0.0
    if eq_res["players"]:
        best_idx = max(range(len(eq_res["players"])), key=lambda i: eq_res["players"][i]["equity_pct"])
        leader_id = active_players[best_idx]["id"]
        leader_equity = eq_res["players"][best_idx]["equity_pct"]

    player_results: dict[str, Any] = {}
    for idx, ap in enumerate(active_players):
        cards = ap["parsed_cards"]
        stats = eq_res["players"][idx]
        cur_desc = describe_evaluated_hand(cards + board if board else cards)
        preflop_info = classify_preflop_hand(cards[0], cards[1])
        outs_info = analyze_outs(cards, board, remaining_deck)
        pot_odds = analyze_pot_odds(pot, to_call, stats["equity_pct"])
        is_leader = ap["id"] == leader_id
        rec = recommend_player_action(
            equity_pct=stats["equity_pct"],
            total_active_players=total_active,
            is_leader=is_leader,
            leader_equity=leader_equity,
            street=board_info["street"],
            outs_info=outs_info,
            board_info=board_info,
            pot_odds=pot_odds,
            hand_cat=cur_desc["category"],
            preflop_info=preflop_info,
        )
        player_results[ap["id"]] = {
            "id": ap["id"],
            "nickname": ap["nickname"],
            "active": True,
            "has_cards": True,
            "win_pct": stats["win_pct"],
            "tie_pct": stats["tie_pct"],
            "lose_pct": stats["lose_pct"],
            "equity_pct": stats["equity_pct"],
            "is_leader": is_leader,
            "current_hand": cur_desc,
            "preflop": preflop_info,
            "outs": outs_info,
            "pot_odds": pot_odds,
            "recommendation": rec,
        }

    for wp in waiting_players:
        is_folded = bool(wp.get("folded"))
        cards = wp.get("parsed_cards") or []
        preflop_info = classify_preflop_hand(cards[0], cards[1]) if len(cards) == 2 else None
        cur_desc = describe_evaluated_hand(cards + board if (len(cards) == 2 and board) else cards) if len(cards) == 2 else None
        player_results[wp["id"]] = {
            "id": wp["id"],
            "nickname": wp["nickname"],
            "active": False,
            "has_cards": len(cards) == 2,
            "win_pct": 0.0,
            "tie_pct": 0.0,
            "lose_pct": 0.0,
            "equity_pct": 0.0,
            "is_leader": False,
            "current_hand": cur_desc,
            "preflop": preflop_info,
            "outs": {"total_outs": 0, "next_card_pct": 0.0, "to_river_pct": 0.0, "draws": []},
            "pot_odds": None,
            "recommendation": {
                "code": "folded" if is_folded else "waiting",
                "label": "Сбросил карты (Пас)" if is_folded else "Введите 2 карты",
                "tone": "muted",
                "reason": "Игрок вышел из текущей раздачи; его карты учтены как мёртвые." if is_folded else "Выберите две карманные карты для расчёта шансов.",
            },
        }

    # Build strategic summary ("Кому играть" + "Как нам лучше играть")
    tactical_tips = build_tactical_tips(
        active_players=active_players,
        player_results=player_results,
        board=board,
        board_info=board_info,
        unknown_opponents=unknown_opponents,
        eq_res=eq_res,
        pot=pot,
        to_call=to_call,
    )

    ranked_active = sorted(
        [player_results[ap["id"]] for ap in active_players],
        key=lambda r: r["equity_pct"],
        reverse=True,
    )

    return {
        "board_info": board_info,
        "players": player_results,
        "ranked_active": ranked_active,
        "leader_id": leader_id,
        "team_win_or_tie_pct": eq_res["team_win_or_tie_pct"],
        "team_equity_pct": eq_res["team_equity_pct"],
        "opponents_win_pct": eq_res["opponents_win_pct"],
        "opponents_equity_pct": eq_res["opponents_equity_pct"],
        "unknown_opponents": unknown_opponents,
        "total_active_players": total_active,
        "remaining_deck_count": len(remaining_deck),
        "method": eq_res["method"],
        "trials": eq_res["trials"],
        "tactical_tips": tactical_tips,
    }


def build_tactical_tips(
    active_players: list[dict[str, Any]],
    player_results: dict[str, Any],
    board: list[int],
    board_info: dict[str, Any],
    unknown_opponents: int,
    eq_res: dict[str, Any],
    pot: float,
    to_call: float,
) -> dict[str, Any]:
    """Generate holistic strategic guidance for the table."""
    if not active_players:
        return {
            "headline": "Введите карты игроков за столом",
            "who_plays": "Пока нет активных игроков с введёнными картами.",
            "bullets": [
                "Каждый игрок вводит свои 2 карманные карты, и система сразу покажет точные шансы на победу.",
                "Укажите количество противников за столом и отмечайте фолды одним нажатием.",
            ],
        }

    ranked = sorted(
        [player_results[ap["id"]] for ap in active_players],
        key=lambda r: r["equity_pct"],
        reverse=True,
    )
    leader = ranked[0]
    total_active = len(active_players) + unknown_opponents

    if len(ranked) == 1:
        who_plays = (
            f"{leader['nickname']} в игре один против {unknown_opponents} оппонент(ов): "
            f"шанс на победу {leader['win_pct']:.1f}% (эквити {leader['equity_pct']:.1f}%)."
        )
    else:
        second = ranked[1]
        who_plays = (
            f"Ведёт {leader['nickname']} ({leader['equity_pct']:.1f}% — {leader['recommendation']['label']}). "
            f"Второй — {second['nickname']} ({second['equity_pct']:.1f}%)."
        )

    bullets: list[str] = []

    # 1. Multiway vs Heads-up strategic note
    if unknown_opponents >= 4:
        bullets.append(
            f"Против {unknown_opponents} неизвестных оппонентов (мультипот на {total_active} чел.) средняя пара и слабый туз резко теряют силу. "
            "Не блефуйте в толпу — ставьте вэлью только с сильными совпадениями, сетами или мощными дро."
        )
    elif unknown_opponents == 1:
        bullets.append(
            "Вы остались 1 на 1 против одного оппонента — даже одна пара или А-хай часто является фаворитом. "
            "Давите ставками на сухих бордах и не давайте бесплатных карт."
        )
    elif unknown_opponents == 0 and len(active_players) >= 2:
        bullets.append(
            "Все внешние оппоненты сбросили карты! Сейчас за банк борются только известные руки в комнате."
        )

    # 2. Friends synergy / blocker check (only relevant for flush draw if >=2 of that suit on board)
    if len(active_players) >= 2:
        board_suit_counts = [0, 0, 0, 0]
        for bc in board:
            board_suit_counts[bc & 3] += 1
        suit_map: dict[int, list[str]] = {0: [], 1: [], 2: [], 3: []}
        for ap in active_players:
            for c in ap["parsed_cards"]:
                suit_map[c & 3].append(ap["nickname"])
        for s_idx, holders in suit_map.items():
            if board_suit_counts[s_idx] >= 2 and len(holders) >= 3:
                unique_holders = list(dict.fromkeys(holders))
                if len(unique_holders) >= 2:
                    bullets.append(
                        f"Блокер-эффект (масть {SUIT_NAMES_RU[s_idx]}): игроки {', '.join(unique_holders)} держат карты этой масти — "
                        "часть аутов на флеш уже вышла из колоды (учтено в расчёте)."
                    )
                    break

        if leader["equity_pct"] - ranked[-1]["equity_pct"] >= 25.0:
            bullets.append(
                f"Большой разрыв в силе рук: {leader['nickname']} ({leader['equity_pct']:.1f}%) заметно сильнее "
                f"{ranked[-1]['nickname']} ({ranked[-1]['equity_pct']:.1f}%). Слабой руке лучше не разгонять банк против лидера."
            )

    # 3. Board danger & bet sizing advice
    street = board_info["street"]
    if street in ("flop", "turn"):
        if board_info["danger_level"] == "high":
            bullets.append(
                f"{board_info['texture']}: при сильной готовой руке ставьте крупно (65–85% банка), чтобы заставить дро оппонентов ошибаться."
            )
        elif board_info["danger_level"] == "low":
            bullets.append(
                f"{board_info['texture']}: безопасная структура — достаточно сбалансированной ставки 33–50% банка для вэлью и контроля."
            )
    elif street == "river":
        bullets.append(
            "На ривере аутов больше нет — оценивайте только готовые комбинации. С сильной рукой добирайте тонким вэлью-бетом, со средней играйте чек-колл."
        )

    # 4. Draw spotlight
    draw_players = [r for r in ranked if r["outs"]["total_outs"] >= 8 and r["equity_pct"] >= 24.0]
    if draw_players and street in ("flop", "turn"):
        dp = draw_players[0]
        bullets.append(
            f"У {dp['nickname']} есть перспективное дро ({dp['outs']['total_outs']} аутов, "
            f"{dp['outs']['to_river_pct']:.1f}% на усиление к риверу)."
        )

    # 5. Team chance summary
    if unknown_opponents > 0 and len(active_players) >= 2:
        bullets.append(
            f"Совместный шанс команды: в {eq_res['team_win_or_tie_pct']:.1f}% раздач выигрывает кто-то из вашей компании "
            f"(против {eq_res['opponents_win_pct']:.1f}% у внешних оппонентов)."
        )

    headline = (
        f"Играет {leader['nickname']} ({leader['equity_pct']:.1f}%)"
        if ranked
        else "Готово к расчёту"
    )

    return {
        "headline": headline,
        "who_plays": who_plays,
        "bullets": bullets,
    }


def analyze_session(hand_history: list[dict[str, Any]]) -> dict[str, Any]:
    """
    Analyze all recorded hands in the session and produce per-player stats,
    style profiles, and group-level coaching recommendations.
    """
    total_hands = len(hand_history)
    if total_hands == 0:
        return {
            "total_hands": 0,
            "player_stats": [],
            "overall_verdict": "Сыграйте хотя бы 1–2 раздачи и нажимайте «Новая раздача», чтобы собрать статистику и получить глубокий разбор вашей игры.",
            "recommendations": [
                "Фиксируйте раздачи кнопкой «Новая раздача» (с указанием победителя, если хотите отслеживать профит и винрейт).",
                "Отмечайте, кто сбросил карты на префлопе, чтобы программа корректно считала вашу частоту входа в игру (VPIP).",
            ],
        }

    stats_by_name: dict[str, dict[str, Any]] = {}
    multiway_loose_entries = 0
    preflop_folds_total = 0
    entries_total = 0
    team_wins = 0
    opp_wins = 0

    for hand in hand_history:
        winner_type = hand.get("winner_type", "unknown")  # 'team', 'opponent', 'unknown'
        if winner_type == "team":
            team_wins += 1
        elif winner_type == "opponent":
            opp_wins += 1

        opponents = hand.get("unknown_opponents", 0)
        for ps in hand.get("players", []):
            name = ps.get("nickname", "Игрок")
            rec = stats_by_name.setdefault(
                name,
                {
                    "nickname": name,
                    "hands": 0,
                    "vpip_count": 0,
                    "folded_preflop": 0,
                    "folded_postflop": 0,
                    "wins": 0,
                    "equity_sum": 0.0,
                    "equity_samples": 0,
                    "weak_preflop_entries": 0,
                },
            )
            rec["hands"] += 1
            if ps.get("folded_preflop"):
                rec["folded_preflop"] += 1
                preflop_folds_total += 1
            else:
                rec["vpip_count"] += 1
                entries_total += 1
                if ps.get("folded"):
                    rec["folded_postflop"] += 1
                if opponents >= 4 and (ps.get("preflop_tier") or 3) >= 4:
                    rec["weak_preflop_entries"] += 1
                    multiway_loose_entries += 1

            if ps.get("equity_pct") is not None and ps.get("had_cards"):
                rec["equity_sum"] += float(ps["equity_pct"])
                rec["equity_samples"] += 1

            if hand.get("winner_player_id") and hand.get("winner_player_id") == ps.get("id"):
                rec["wins"] += 1

    player_stats = []
    for name, st in stats_by_name.items():
        h = max(1, st["hands"])
        vpip = round((st["vpip_count"] / h) * 100.0, 1)
        avg_eq = round(st["equity_sum"] / st["equity_samples"], 1) if st["equity_samples"] else 0.0
        win_rate = round((st["wins"] / h) * 100.0, 1)

        if st["hands"] < 3:
            style = "Сбор данных (< 3 раздач)"
            advice = "Сыграйте ещё пару раздач для точного определения стиля."
        elif vpip >= 58:
            style = "Лузовый (частый вход)"
            advice = "Слишком частый вход в банк: сбрасывайте слабые разномастные карты без позиции."
        elif vpip <= 22:
            style = "Тайтовый (осторожный)"
            advice = "Вы играете только премиум — добавьте больше рук с Баттона (BTN) и Катоффа (CO)."
        elif avg_eq >= 38:
            style = "Тайтово-агрессивный"
            advice = "Отличный подбор стартовых рук и высокое среднее эквити. Продолжайте в том же духе!"
        else:
            style = "Сбалансированный"
            advice = "Ровная игра; следите за шансами банка на тёрне и ривере."

        if st["weak_preflop_entries"] >= 2:
            advice = "Замечены входы со слабыми руками в крупные мультипоты — сузьте диапазон колла."

        player_stats.append({
            "nickname": name,
            "hands": st["hands"],
            "vpip_pct": vpip,
            "avg_equity_pct": avg_eq,
            "wins": st["wins"],
            "win_rate_pct": win_rate,
            "style": style,
            "advice": advice,
        })

    player_stats.sort(key=lambda x: (x["wins"], x["avg_equity_pct"]), reverse=True)

    recommendations: list[str] = []
    if multiway_loose_entries >= 2:
        recommendations.append(
            f"Зафиксировано {multiway_loose_entries} входов со слабыми картами против 4+ оппонентов. "
            "Совет: сократите коллы со слабыми тузами (A2o-A8o) и разномастным бродвеем (KTo, QJo) из ранней позиции."
        )
    avg_vpip = (entries_total / max(1, entries_total + preflop_folds_total)) * 100.0
    if total_hands >= 3:
        if avg_vpip > 55.0:
            recommendations.append(
                f"Средний VPIP компании высокий ({avg_vpip:.0f}%). На полном столе оптимальный диапазон входа — 20–32% рук."
            )
        elif avg_vpip < 22.0:
            recommendations.append(
                f"Компания играет очень осторожно (VPIP {avg_vpip:.0f}%). С позиции дилера (BTN) можно чаще атаковать блайнды."
            )
        else:
            recommendations.append(
                f"Хорошая дисциплина префлоп-входа (средний VPIP {avg_vpip:.0f}%). Фокусируйтесь на доборе с готовых рук на тёрне и ривере."
            )
    else:
        recommendations.append(
            "После 3 и более раздач система оценит ваш префлоп-диапазон (VPIP) и покажет, кто играет слишком широко или слишком осторожно."
        )

    hands_word = plural_ru(total_hands, "раздачу", "раздачи", "раздач")
    if team_wins + opp_wins > 0:
        wr = round((team_wins / (team_wins + opp_wins)) * 100.0, 1)
        overall_verdict = (
            f"За {total_hands} {hands_word} ваша компания забрала {team_wins} из {team_wins + opp_wins} отмеченных банков ({wr}%)."
        )
    else:
        overall_verdict = (
            f"Проанализировано {total_hands} {hands_word}. Отмечайте победителя при завершении раздачи, чтобы отслеживать точный винрейт."
        )

    recommendations.append(
        "Золотое правило за столом: когда кто-то из друзей уже имеет 55%+ эквити, остальным невыгодно перебивать его вскрытыми или маргинальными руками — лучше выбивать чужих или тихо сбрасывать."
    )

    return {
        "total_hands": total_hands,
        "player_stats": player_stats,
        "overall_verdict": overall_verdict,
        "recommendations": recommendations,
    }


def generate_preflop_matrix() -> list[list[dict[str, Any]]]:
    """Generate 13x13 Texas Hold'em starting hand matrix (A down to 2) with Chen tiering."""
    matrix: list[list[dict[str, Any]]] = []
    for row_idx in range(12, -1, -1):
        row_cells = []
        for col_idx in range(12, -1, -1):
            if row_idx == col_idx:
                c0 = (row_idx << 2) | 0
                c1 = (col_idx << 2) | 1
            elif col_idx < row_idx:
                # Upper right triangle -> suited
                c0 = (row_idx << 2) | 0
                c1 = (col_idx << 2) | 0
            else:
                # Lower left triangle -> offsuit
                c0 = (col_idx << 2) | 0
                c1 = (row_idx << 2) | 1
            info = classify_preflop_hand(c0, c1)
            row_cells.append({
                "code": info["code"],
                "tier": info["tier"],
                "chen": info["chen_score"],
            })
        matrix.append(row_cells)
    return matrix
