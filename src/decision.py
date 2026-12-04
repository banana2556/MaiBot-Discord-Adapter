"""決策模型（System One 格式）：Jev（TypeSafe）和 vLLM-SR Decision 都用同一個 ``POST /v1/systemone``。

只回每個選項的機率、不生成文字，適合「這則在接哪一串」「哪筆記憶有關」這類快速判斷。
請求 ``{"model", "state": 文字, "questions": {問題ID: {"type", "instructions", "criteria"}}, "images": [data URL]}``，
回應 ``{"answers": {問題ID: {"type": "choice", "choice", "probabilities", "confidence"}}}``。
"""

import asyncio
import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import aiohttp

from .life.common import load_state, save_state

TIMEOUT_SECONDS = 2.5
# 統計頁保留幾天的每日計數、最近幾次的明細
HISTORY_DAYS = 14
RECENT_LIMIT = 50
# 判斷：calls 次數、failed 請求失敗、latency_ms 延遲總和；送出（planner 用 discord_emote）：sends 成功、send_failed 沒送成
DAY_COUNTERS = ("calls", "failed", "latency_ms", "sends", "send_failed", "send_latency_ms")


async def ask(
    config: Any,
    state: str,
    questions: Dict[str, Any],
    logger: Any,
    *,
    images: Optional[List[str]] = None,
    timeout: float = TIMEOUT_SECONDS,
) -> Optional[Dict[str, Any]]:
    """問決策模型。

    Args:
        config: ``DecisionConfig``，用到 base_url、api_key、model。
        state: 問題針對的內容；vLLM-SR 只收字串。
        questions: 問題 ID -> 問題定義。
        logger: 日誌器。
        images: 附帶的圖片 data URL（PNG / JPEG / WebP），問題可以照順序指稱它們。
        timeout: 整次請求的秒數上限；帶圖時要給長一點。

    Returns:
        按問題 ID 的 answers；請求失敗或回應格式不對時回傳 None，呼叫端退回原本的做法。
    """
    body: Dict[str, Any] = {"model": config.model, "state": state, "questions": questions}
    if images:
        body["images"] = images
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=timeout)) as session:
            async with session.post(
                f"{config.base_url.strip().rstrip('/')}/v1/systemone",
                json=body,
                headers={"Authorization": f"Bearer {config.api_key.strip()}"},
            ) as response:
                data = await response.json(content_type=None)
                if response.status != 200:
                    logger.warning(f"決策模型回傳 HTTP {response.status}：{data}")
                    return None
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
        logger.warning(f"決策模型請求失敗：{exc!r}")
        return None
    answers = data.get("answers") if isinstance(data, dict) else None
    return answers if isinstance(answers, dict) else None


class TopicDecisionJournal:
    """持久化分題決策的 ID、候選與答案，不儲存私人訊息正文或憑證。"""

    def __init__(self, path: Path) -> None:
        self.path = path

    def record(self, session_id: str, questions: Dict[str, Any], keys: Dict[str, Any], answers: Optional[Dict[str, Any]], store: Dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if not self.path.exists():
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
            os.close(fd)
        with sqlite3.connect(self.path) as db:
            db.execute("CREATE TABLE IF NOT EXISTS topic_decisions (id INTEGER PRIMARY KEY, chat TEXT NOT NULL, msg_id TEXT NOT NULL, payload TEXT NOT NULL)")
            for question_id, key in keys.items():
                choices = {name: {"kind": kind, "target": target} for name, (kind, target) in key["options"].items()}
                choices["none"] = {"kind": "new", "target": None}
                answer = (answers or {}).get(question_id)
                answer = answer if isinstance(answer, dict) else {}
                result = {"choice": answer.get("choice"), "probabilities": answer.get("probabilities", {})}
                payload = {
                    "question_id": question_id,
                    "msg_id": key["msg_id"],
                    "question": questions[question_id],
                    "message": {
                        "quote": key["message"].get("quote") or "",
                        "time": key["message"].get("time"),
                        "self": bool(key["message"].get("self")),
                    },
                    "candidates": choices,
                    "answer": result,
                    "store_version": {"topic_count": len(store["topics"]), "next": store["next"]},
                }
                db.execute("INSERT INTO topic_decisions(chat,msg_id,payload) VALUES (?,?,?)", (session_id, key["msg_id"], json.dumps(payload, ensure_ascii=False)))

    def read(self, session_id: str) -> List[Dict[str, Any]]:
        if not self.path.exists():
            return []
        with sqlite3.connect(f"file:{self.path}?mode=ro", uri=True) as db:
            return [json.loads(row[0]) for row in db.execute("SELECT payload FROM topic_decisions WHERE chat=? ORDER BY id", (session_id,))]


class DecisionStats:
    """決策模型的紀錄：每天的計數、最近的話題分析與送出的表情，供「DC生活 → 話題分析」頁面顯示。

    ``state = {"days": {日期: {計數}}, "decisions": [新的在前], "sends": [新的在前], "last_test": {...}}``；
    path 為 None 時只放記憶體。
    """

    def __init__(self, path: Optional[Path]) -> None:
        self._path = path
        self.state: Dict[str, Any] = load_state(path) if path else {}

    def record_decision(
        self,
        now: datetime,
        chat: str,
        message: str,
        latency_ms: int,
        *,
        failed: bool = False,
        topics: str = "",
        recall: str = "",
        context: str = "",
        recall_detail: str = "",
        columns: Optional[Dict[str, str]] = None,
        view: Optional[Dict[str, Any]] = None,
    ) -> None:
        """記一次話題分析；失敗的請求不算進平均延遲（多半是逾時，會把平均拉歪）。

        Args:
            message: 這輪的焦點（要回的那則）。
            failed: 分話題的請求失敗。
            topics: 這次分配的摘要（topics.apply_topics），例如「#3→串2」。
            recall: 聯想的摘要：看不看得懂、想到哪筆記憶、幾個人有記憶、有沒有上網。
            context: 決策模型看到的群聊（# 編號和分配摘要對得上），給判斷詳情看。
            recall_detail: 聯想的經過（用什麼關鍵字查、查到什麼、給 planner 什麼），給判斷詳情看。
            columns: 話題分析頁的欄位：話題串、看得懂嗎、想起的記憶。
            view: 「話題串」頁畫泡泡用的結構（recall.recall_view）。
        """
        day = self._day(now.date().isoformat())
        day["calls"] += 1
        if failed:
            day["failed"] += 1
        else:
            day["latency_ms"] += latency_ms
        self._push(
            "decisions",
            {
                "time": now.isoformat(timespec="seconds"),
                "chat": chat,
                "message": message,
                "failed": failed,
                "latency_ms": latency_ms,
                "topics": topics,
                "recall": recall,
                "context": context,
                "recall_detail": recall_detail,
                "columns": dict(columns or {}),
                "view": dict(view or {}),
            },
        )

    def record_send(
        self, now: datetime, chat: str, kind: str, latency_ms: int, *, picked: str = "", score: float = 0.0, ok: bool = True
    ) -> None:
        """記一次挑表情並送出。

        Args:
            kind: 目前只有 tool（planner 用 discord_emote）。
            picked: 選中的表情或貼圖名稱。
            score: 向量相似度；沒用向量挑時為 0。
            ok: 有沒有送出去。
        """
        day = self._day(now.date().isoformat())
        if ok:
            day["sends"] += 1
            day["send_latency_ms"] += latency_ms
        else:
            day["send_failed"] += 1
        self._push(
            "sends",
            {
                "time": now.isoformat(timespec="seconds"),
                "chat": chat,
                "kind": kind,
                "picked": picked,
                "score": round(score, 3),
                "latency_ms": latency_ms,
                "ok": ok,
            },
        )

    def set_last_test(self, now: datetime, ok: bool, detail: str) -> None:
        self.state["last_test"] = {"time": now.isoformat(timespec="seconds"), "ok": ok, "detail": detail}
        self._save()

    def reset(self) -> None:
        self.state = {}
        self._save()

    def _push(self, key: str, item: Dict[str, Any]) -> None:
        items = self.state.setdefault(key, [])
        items.insert(0, item)
        del items[RECENT_LIMIT:]
        self.state["days"] = dict(sorted(self.state["days"].items())[-HISTORY_DAYS:])
        self._save()

    def _day(self, date: str) -> Dict[str, int]:
        day = self.state.setdefault("days", {}).setdefault(date, {})
        for key in DAY_COUNTERS:
            day.setdefault(key, 0)
        return day

    def _save(self) -> None:
        if self._path:
            save_state(self._path, self.state)
