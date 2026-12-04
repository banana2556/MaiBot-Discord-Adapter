"""話題串：每則訊息分配到話題串（回覆、她自己說的用規則；其餘問決策模型），只有網址的先等卡片，圖片直接附給決策模型。"""

import asyncio

from test_emote import FUNNY, LAUGH, LATEST, _env, _inbound, _message_item, _topics
from test_recall import _item, _planner, _run, _setup
from test_typing_indicator import _load_adapter_module

topics = _load_adapter_module("src.topics")
alias = _load_adapter_module("src.emote").display_message_id


def _msg(msg_id, user, text, time, self_message=False, quote=""):
    return {"msg_id": msg_id, "user": user, "text": text, "self": self_message, "quote": quote, "time": time}


def test_preview_pending_is_carried_from_discord_to_topic_state(monkeypatch) -> None:
    from test_inbound_content import _manager, _message
    client_module = _load_adapter_module("src.recv_handler.discord_client")
    monkeypatch.setattr(client_module, "LINK_PREVIEW_POLL_SECONDS", 0.01)
    monkeypatch.setattr(client_module, "LINK_PREVIEW_WAIT_SECONDS", 0.02)
    routed = []
    manager = _manager(client_module, routed)
    asyncio.run(manager._on_message(_message(content="這個活動 https://example.com/post")))
    assert routed[0]["message_info"]["additional_config"]["discord_preview_pending"] is True


def test_link_with_caption_waits_for_preview_before_topic_assignment() -> None:
    store = topics.new_store()
    first = _msg("first", "甲", "今天約釣魚", 1000.0)
    topics.add_member(store, None, first, topics.topic_line(first, {}))
    linked = _msg("linked", "乙", "這個活動 https://example.com/post", 1010.0)
    numbers = {id(linked): "1"}
    questions, keys, _ = topics.topic_questions(store, [linked], numbers, {"linked": {"preview_pending": True}}, 1010.0 + topics.PENDING_SECONDS + 1)
    assert not questions and not keys and "linked" not in store["of"]
    card = {"linked": {"preview_pending": True, "card": "[卡片: 釣魚活動]"}}
    questions, keys, _ = topics.topic_questions(store, [linked], numbers, card, 1011.0)
    assert "釣魚活動" in questions["topic_1"]["instructions"]


def test_preview_image_waits_for_description_even_with_caption() -> None:
    store = topics.new_store()
    first = _msg("first", "甲", "聊遊戲", 1000.0)
    topics.add_member(store, None, first, topics.topic_line(first, {}))
    image = _msg("image", "乙", "這張圖 [圖片]", 1010.0)
    numbers = {id(image): "1"}
    entry = {"image": "Q" * 200, "image_hash": "h1"}
    questions, _, _ = topics.topic_questions(store, [image], numbers, {"image": entry}, 1010.0)
    assert not questions and "image" not in store["of"]
    entry["image_desc"] = "釣魚活動現場"
    questions, _, _ = topics.topic_questions(store, [image], numbers, {"image": entry}, 1011.0)
    assert "釣魚活動現場" in questions["topic_1"]["instructions"]


def test_rules_pending_links_images_and_answers() -> None:
    window = [
        _msg("a", "小明", "週六吃火鍋嗎", 1000.0),
        _msg("me", "麥麥", "好啊", 1010.0, self_message=True),
        _msg("b", "阿華", "我顯卡燒了", 1020.0),
        _msg("c", "小美", "https://x.com/abc", 1030.0),
        _msg("d", "阿傑", "[圖片]", 1040.0),
        _msg("e", "小明", "麻辣的", 1050.0, quote="a"),
    ]
    numbers = {id(m): str(n) for n, m in enumerate((m for m in window if not m["self"]), 1)}
    remembered = {"a": {"addressed": True}, "d": {"image": "Q" * 200}}
    store = topics.new_store()
    questions, keys, images = topics.topic_questions(store, window, numbers, remembered, now=1060.0)

    assert store["of"]["a"] == store["of"]["me"]
    assert list(questions) == ["topic_2", "topic_4", "topic_5"], "回覆也需判斷，只有網址先等卡片"
    assert "最後一則是 0 分鐘前" in questions["topic_2"]["criteria"]["t1"] and "none" in questions["topic_2"]["criteria"]
    assert "m2" in questions["topic_4"]["criteria"], "這輪前面剛問的那則也能選"
    assert images == ["data:image/png;base64," + "Q" * 200] and "附圖第 1 張" in questions["topic_4"]["instructions"]

    summary = topics.apply_topics(store, keys, {"topic_2": {"choice": "none"}, "topic_4": {"choice": "m2"}, "topic_5": {"choice": "t1"}})
    assert store["of"]["e"] == store["of"]["a"]
    assert store["of"]["b"] == store["of"]["d"] != store["of"]["a"] and summary.startswith("#2→串")

    # 已知預覽仍待到：不能把裸網址當成最後內容
    remembered["c"] = {"preview_pending": True}
    later, _, _ = topics.topic_questions(store, window, numbers, remembered, now=1060.0 + topics.PENDING_SECONDS)
    assert list(later) == [], "已知 Discord 預覽待到時不能拿裸網址永久分串"
    # 無法確定會有預覽的舊資料走原本 20 秒保底
    remembered["c"] = {}
    later, _, _ = topics.topic_questions(store, window, numbers, remembered, now=1060.0 + topics.PENDING_SECONDS)
    assert list(later) == ["topic_3"]
    # 卡片晚到補記後就有內容
    assert not topics.lacks_content(topics.with_card(window[3], {"card": "[卡片: Suica 新角色是兔子]"}))

    # 連結有預覽文字時不附它的預覽圖
    linked = [_msg("x", "五星", "https://perfectpitchtw.vercel.app/ [链接预览: 音痴檢定]", 2000.0)]
    _, _, none = topics.topic_questions(topics.new_store() | {"topics": store["topics"], "of": dict(store["of"])}, linked,
                                        {id(linked[0]): "1"}, {"x": {"image": "P" * 200}}, now=2000.0)
    assert none == []


def test_newest_messages_are_assigned_first_and_focus_ids_keep_later_arrivals() -> None:
    """剛重啟時上下文裡全是沒分過的：一輪只問最新的 ASSIGN_LIMIT 則，焦點（最新的）一定分得到。"""
    window = [_msg(f"m{n}", "小明", f"第 {n} 句", 1000.0 + n) for n in range(10)]
    numbers = {id(m): str(n) for n, m in enumerate(window, 1)}
    store = topics.new_store()
    questions, _, _ = topics.topic_questions(store, window, numbers, {}, now=2000.0)
    assert list(store["of"]) == ["m4"] and list(questions) == [f"topic_{n}" for n in range(6, 11)], (
        "最舊的 4 則不分；第 5 則還沒有任何串，直接開一串"
    )
    store = {"of": {"m8": 1, "m9": 1}, "topics": {1: {"members": ["m8", "m9"], "lines": [], "last": 0.0}}}
    assert topics.focus_ids(store, "m9", ["m7", "m8", "m9", "x", "y"]) == ["m8", "m9"], "未判定的後來訊息不能混入其他串"
    assert topics.focus_ids(store, "m7", ["m8"]) == [], "焦點不在這輪上下文時不過濾"


def test_reply_to_another_subject_must_be_judged_not_inherited() -> None:
    store = topics.new_store()
    original = _msg("t1", "甲", "T1 比賽", 1000.0)
    topics.add_member(store, None, original, topics.topic_line(original, {}))
    reply = _msg("sale", "乙", "遊戲特價", 1010.0, quote="t1")
    questions, keys, _ = topics.topic_questions(store, [reply], {id(reply): "1"}, {}, 1010.0)
    assert "topic_1" in questions and "t1" in questions["topic_1"]["criteria"]
    topics.apply_topics(store, keys, {"topic_1": {"choice": "none"}})
    assert store["of"]["sale"] != store["of"]["t1"]


def test_topic_candidate_retains_semantic_anchor_when_recent_lines_are_fillers() -> None:
    store = topics.new_store()
    first = _msg("superframe", "甲", "抽卡出超框", 1000.0)
    tid = topics.add_member(store, None, first, topics.topic_line(first, {}))
    image = _msg("deck", "甲", "[圖片：組卡界面，九張卡，粉色怪獸]", 1010.0)
    topics.add_member(store, tid, image, topics.topic_line(image, {}))
    for number, text in enumerate(("喔漏", "你知道的"), 1):
        m = _msg(f"filler{number}", "甲", text, 1010.0 + number)
        topics.add_member(store, tid, m, topics.topic_line(m, {}))
    shop = _msg("shop", "乙", "[圖片：商城寶石禮包]", 1013.0)
    questions, _, _ = topics.topic_questions(store, [shop], {id(shop): "1"}, {}, 1013.0)
    criterion = questions["topic_1"]["criteria"][f"t{tid}"]
    assert "組卡界面" in criterion, "近期簡短接話不可洗掉決定話題的圖片內容"
    assert "商城寶石禮包" in questions["topic_1"]["instructions"]


def test_long_running_thread_is_offered_for_semantic_continuation() -> None:
    """不靠 45/10 門檻硬切；延續與轉題都由可見內容決定。"""
    store = topics.new_store()
    start = _msg("start", "甲", "抽卡超框", 1000.0)
    tid = topics.add_member(store, None, start, topics.topic_line(start, {}))
    previous = _msg("previous", "乙", "超框", 2800.0)
    topics.add_member(store, tid, previous, topics.topic_line(previous, {}))
    continuation = _msg("continuation", "丙", "我的超框也出閃", 3820.0)
    questions, keys, _ = topics.topic_questions(store, [continuation], {id(continuation): "1"}, {}, 3820.0)
    assert f"t{tid}" in questions["topic_1"]["criteria"]
    topics.apply_topics(store, keys, {"topic_1": {"choice": f"t{tid}"}})
    assert store["of"]["continuation"] == tid


def test_empty_quote_is_not_labeled_as_explicit_reply() -> None:
    store = topics.new_store()
    old = _msg("", "甲", "舊訊息沒有 ID", 1000.0)
    tid = topics.add_member(store, None, old, topics.topic_line(old, {}))
    new = _msg("new", "丙", "新話題", 1010.0)
    questions, _, _ = topics.topic_questions(store, [new], {id(new): "1"}, {}, 1010.0)
    assert "這則回覆了本串" not in questions["topic_1"]["criteria"][f"t{tid}"]


def test_secret_pack_new_topic_keeps_superframe_out_of_focus() -> None:
    """保留候選供語意判斷；模型選新串後上下文不可混入舊超框。"""
    store = topics.new_store()
    superframe = _msg("superframe", "甲", "抽卡超框", 1000.0)
    old_tid = topics.add_member(store, None, superframe, topics.topic_line(superframe, {}))
    shop = _msg("shop", "乙", "[圖片：商城禮包]", 1010.0)
    secret = _msg("secret", "乙", "這兩張開秘密包", 1011.0)
    window = [shop, secret]
    questions, keys, _ = topics.topic_questions(store, window, {id(shop): "1", id(secret): "2"}, {}, 1011.0)
    assert f"t{old_tid}" in questions["topic_1"]["criteria"]
    assert "m1" in questions["topic_2"]["criteria"]
    topics.apply_topics(store, keys, {"topic_1": {"choice": "none"}, "topic_2": {"choice": "m1"}})
    assert store["of"]["secret"] == store["of"]["shop"] != old_tid
    assert "superframe" not in topics.focus_ids(store, "secret", ["superframe", "shop", "secret"])


def test_analyze_persists_topic_decision_candidates_and_answer(monkeypatch, tmp_path) -> None:
    env = _env(monkeypatch, answers=[{"topic_2": {"choice": "none", "probabilities": {"none": 0.91}}}])
    env.plugin._topic_decision_journal = _load_adapter_module("src.decision").TopicDecisionJournal(tmp_path / "decisions.sqlite3")
    old = _message_item(alias(FUNNY), "甲", "抽卡超框")
    new = _message_item(alias(LATEST), "乙", "商城禮包")
    env.plugin._topics["s1"] = topics.new_store()
    first = _msg(alias(FUNNY), "甲", "抽卡超框", 1000.0)
    topics.add_member(env.plugin._topics["s1"], None, first, topics.topic_line(first, {}))
    env.plugin._remember_inbound("s1", _inbound(LATEST))
    kwargs = _planner()
    kwargs["items"][2:] = [old, new]
    _run(env, kwargs)
    rows = env.plugin._topic_decision_journal.read("s1")
    assert rows and rows[-1]["msg_id"] == alias(LATEST)
    assert rows[-1]["answer"]["choice"] == "none"


def test_topic_journal_failure_does_not_break_planner(monkeypatch, tmp_path) -> None:
    env = _env(monkeypatch, answers=[{"topic_2": {"choice": "none"}}])
    journal = _load_adapter_module("src.decision").TopicDecisionJournal(tmp_path / "missing" / "journal.sqlite3")
    def unavailable(*args, **kwargs):
        raise OSError("disk unavailable")
    journal.record = unavailable
    env.plugin._topic_decision_journal = journal
    old = _message_item(alias(FUNNY), "甲", "抽卡超框")
    new = _message_item(alias(LATEST), "乙", "商城禮包")
    store = topics.new_store()
    first = _msg(alias(FUNNY), "甲", "抽卡超框", 1000.0)
    topics.add_member(store, None, first, topics.topic_line(first, {}))
    env.plugin._topics["s1"] = store
    env.plugin._remember_inbound("s1", _inbound(LATEST))
    kwargs = _planner()
    kwargs["items"][2:] = [old, new]
    result = _run(env, kwargs)
    assert alias(LATEST) in store["of"]
    assert result["items"]


def test_topic_decision_journal_records_candidate_and_model_answer_without_private_text(tmp_path) -> None:
    from test_typing_indicator import _load_adapter_module
    journal = _load_adapter_module("src.decision").TopicDecisionJournal(tmp_path / "decisions.sqlite3")
    store = topics.new_store()
    old = _msg("superframe", "甲", "私人超框內容", 1000.0)
    tid = topics.add_member(store, None, old, topics.topic_line(old, {}))
    incoming = _msg("shop", "乙", "私人禮包內容", 1010.0)
    questions, keys, _ = topics.topic_questions(store, [incoming], {id(incoming): "1"}, {}, 1010.0)
    answers = {"topic_1": {"choice": "none", "probabilities": {f"t{tid}": 0.1, "none": 0.9}}}
    journal.record("s1", questions, keys, answers, store)
    topics.apply_topics(store, keys, answers)
    rows = journal.read("s1")
    assert len(rows) == 1 and rows[0]["msg_id"] == "shop"
    assert rows[0]["candidates"] == {f"t{tid}": {"kind": "topic", "target": tid}, "none": {"kind": "new", "target": None}}
    assert rows[0]["answer"]["choice"] == "none" and rows[0]["answer"]["probabilities"]["none"] == 0.9
    assert rows[0]["store_version"]["topic_count"] == 1
    assert rows[0]["question"] == questions["topic_1"]
    assert rows[0]["message"]["quote"] == ""
    assert (tmp_path / "decisions.sqlite3").stat().st_mode & 0o077 == 0


def test_long_running_thread_still_allows_explicit_reply() -> None:
    store = topics.new_store()
    beginning = _msg("superframe", "甲", "超框與 UR 粉", 1000.0)
    tid = topics.add_member(store, None, beginning, topics.topic_line(beginning, {}))
    recent = _msg("last-superframe", "乙", "超框法克", 2800.0)
    topics.add_member(store, tid, recent, topics.topic_line(recent, {}))
    reply = _msg("reply", "丙", "回答超框", 3820.0, quote="superframe")
    questions, _, _ = topics.topic_questions(store, [reply], {id(reply): "1"}, {}, 3820.0)
    assert "t1" in questions["topic_1"]["criteria"]


def test_legacy_giant_thread_is_not_an_active_candidate() -> None:
    store = topics.new_store()
    for i in range(60):
        message = _msg(f"old{i}", "甲", f"不同舊消息 {i}", 1000.0 + i)
        topics.add_member(store, 1 if i else None, message, topics.topic_line(message, {}))
    # 線上資料由舊版本寫入，沒有建立時間；保持原歷史但不讓它繼續吸收新訊息。
    del store["topics"][1]["created"]
    incoming = _msg("new", "乙", "T1 比賽", 1070.0)
    questions, _, _ = topics.topic_questions(store, [incoming], {id(incoming): "1"}, {}, 1070.0)
    assert "t1" not in questions.get("topic_1", {}).get("criteria", {})
    assert store["of"].get("new") != 1


def test_unclassified_focus_is_isolated_not_all_chat() -> None:
    store = topics.new_store()
    old = _msg("old", "甲", "T1 比賽", 1000.0)
    topics.add_member(store, None, old, topics.topic_line(old, {}))
    assert topics.focus_ids(store, "new", ["old", "new"]) == ["new"]


def test_invalid_or_missing_model_answer_does_not_create_a_thread() -> None:
    store = topics.new_store()
    old = _msg("old", "甲", "T1 比賽", 1000.0)
    topics.add_member(store, None, old, topics.topic_line(old, {}))
    newer = _msg("new", "乙", "遊戲特價", 1010.0)
    questions, keys, _ = topics.topic_questions(store, [newer], {id(newer): "1"}, {}, 1010.0)
    assert questions
    assert topics.apply_topics(store, keys, {"topic_1": {"choice": "bad"}}) == ""
    assert "new" not in store["of"]


def test_candidate_count_is_bounded_and_quoted_thread_remains_eligible() -> None:
    store = topics.new_store()
    for i in range(12):
        m = _msg(f"past{i}", "甲", f"話題 {i}", 1000.0 + i)
        topics.add_member(store, None, m, topics.topic_line(m, {}))
    msg = _msg("reply", "乙", "另一個問題", 1040.0, quote="past0")
    questions, _, _ = topics.topic_questions(store, [msg], {id(msg): "1"}, {}, 1040.0)
    candidate_ids = [key for key in questions["topic_1"]["criteria"] if key.startswith("t")]
    assert "t1" in candidate_ids and len(candidate_ids) <= topics.LIVE_TOPICS + 1


def test_sent_reply_does_not_reactivate_legacy_giant(monkeypatch) -> None:
    from test_emote import _env

    env = _env(monkeypatch)
    plugin = env.plugin
    store = topics.new_store()
    msg = _msg("legacy", "甲", "老話題", 1000.0)
    tid = topics.add_member(store, None, msg, topics.topic_line(msg, {}))
    del store["topics"][tid]["created"]
    plugin._topics["s1"] = store
    plugin._focus["s1"] = "legacy"
    plugin._join_focus({"session_id": "s1", "message_id": "her-next", "raw_message": [{"type": "text", "data": "好的"}]})
    assert "her-next" not in store["of"], "舊巨串不應因 Bot 發言又重新活化"


def test_reminder_delivery_does_not_join_stale_cafe_focus(monkeypatch) -> None:
    from test_emote import _env

    env = _env(monkeypatch)
    plugin = env.plugin
    store = topics.new_store()
    cafe = _msg("cafe", "甲", "咖啡店聯名活動", 1000.0)
    cafe_id = topics.add_member(store, None, cafe, topics.topic_line(cafe, {}))
    plugin._topics["s1"] = store
    plugin._focus["s1"] = "cafe"
    plugin._reminder_delivery["s1"] = {"content": "提醒五日第二場釣魚", "topic": None}
    plugin._join_focus({"session_id": "s1", "message_id": "bot1", "raw_message": [{"type": "text", "data": "提醒五日第二場釣魚"}]})
    reminder_id = store["of"]["bot1"]
    assert reminder_id != cafe_id
    assert store["topics"][reminder_id]["items"][0]["text"] == "提醒五日第二場釣魚"
    plugin._join_focus({"session_id": "s1", "message_id": "bot2", "raw_message": [{"type": "text", "data": "還有五分鐘"}]})
    assert store["of"]["bot2"] == reminder_id
    assert store["topics"][cafe_id]["members"] == ["cafe"]
    plugin._remember_inbound("s1", {"message_id": "human", "message_info": {"group_info": {"group_id": "g"}, "user_info": {"user_id": "u"}}, "raw_message": []})
    plugin._join_focus({"session_id": "s1", "message_id": "bot3", "raw_message": [{"type": "text", "data": "回到舊話題"}]})
    assert "s1" not in plugin._reminder_delivery, "有真人接話後不再將 Bot 的其他發言錯當同一次提醒"


def test_model_failure_retries_unassigned_reply() -> None:
    store = topics.new_store()
    old = _msg("old", "甲", "T1 比賽", 1000.0)
    topics.add_member(store, None, old, topics.topic_line(old, {}))
    reply = _msg("reply", "乙", "遊戲特價", 1040.0, quote="old")
    window = [old, reply]
    numbers = {id(reply): "1", id(old): "0"}
    questions, _, _ = topics.topic_questions(store, window, numbers, {}, 1040.0)
    assert list(questions) == ["topic_1"]
    assert "reply" not in store["of"]
    retry, keys, _ = topics.topic_questions(store, window, numbers, {}, 1050.0)
    assert list(retry) == ["topic_1"]
    topics.apply_topics(store, keys, {"topic_1": {"choice": "none"}})
    assert store["of"]["reply"] != store["of"]["old"]


def test_expired_own_message_starts_new_segment() -> None:
    store = topics.new_store()
    old = _msg("old", "甲", "舊話題", 1000.0)
    tid = topics.add_member(store, None, old, topics.topic_line(old, {}))
    own = _msg("mine", "麥麥", "重新討論", 1000.0 + topics.SEGMENT_SECONDS + 1,
               self_message=True, quote="old")
    topics.topic_questions(store, [old, own], {}, {}, own["time"])
    assert store["of"]["mine"] != tid
    assert store["topics"][store["of"]["mine"]]["members"] == ["mine"]


def test_expired_reply_opens_new_segment_without_extending_parent() -> None:
    store = topics.new_store()
    old = _msg("old", "甲", "舊話題", 1000.0)
    parent = topics.add_member(store, None, old, topics.topic_line(old, {}))
    reply = _msg("reply", "乙", "重新問", 1000.0 + topics.SEGMENT_SECONDS + 1, quote="old")
    questions, _, _ = topics.topic_questions(store, [reply], {id(reply): "1"}, {}, reply["time"])
    assert not questions, "沒有任何活躍候選時明確開新段，不重啟過期巨串"
    assert store["of"]["reply"] != parent and store["topics"][parent]["members"] == ["old"]


def test_legacy_own_message_is_preserved_in_new_segment() -> None:
    store = topics.new_store()
    old = _msg("legacy", "甲", "舊話題", 1000.0)
    parent = topics.add_member(store, None, old, topics.topic_line(old, {}))
    del store["topics"][parent]["created"]
    own = _msg("mine", "麥麥", "回覆", 1010.0, self_message=True, quote="legacy")
    topics.topic_questions(store, [old, own], {}, {}, own["time"])
    assert store["of"]["mine"] != parent and store["topics"][parent]["members"] == ["legacy"]


def test_apply_topics_is_idempotent() -> None:
    store = topics.new_store()
    old = _msg("old", "甲", "第一題", 1000.0)
    topics.add_member(store, None, old, topics.topic_line(old, {}))
    incoming = _msg("second", "乙", "第二題", 1010.0)
    _, keys, _ = topics.topic_questions(store, [incoming], {id(incoming): "1"}, {}, 1010.0)
    answers = {"topic_1": {"choice": "none"}}
    topics.apply_topics(store, keys, answers)
    tid = store["of"]["second"]
    topics.apply_topics(store, keys, answers)
    assert store["of"]["second"] == tid
    assert sum(m == "second" for topic in store["topics"].values() for m in topic["members"]) == 1


def test_recall_reads_the_focus_thread(monkeypatch) -> None:
    """分好話題後聯想直接拿焦點所在的串：火鍋那串不拿去寫關鍵字。"""
    split = _topics(topic_1="none", topic_2="none", topic_3="m1", topic_4="m2")
    understood = {"recall_understand": {"choice": "yes", "probabilities": {"yes": 0.9}}}
    env, calls = _setup(monkeypatch, [split, understood], {})
    planner = _planner()
    old = "1567700000000000009"
    env.plugin._remember_inbound("s1", {"platform": "discord", "session_id": "s1", "message_id": old, "message_info": {
        "additional_config": {}, "user_info": {"user_id": "u9"}, "group_info": {"group_id": "10"}}, "raw_message": []})
    planner["items"][2:] = [
        _item(alias(old), "海苔", "週六吃火鍋嗎"),
        _item(alias(FUNNY), "阿傑", "我顯卡燒了"),
        _item(alias(LAUGH), "小美", "麻辣的可以嗎"),
        _item(alias(LATEST), "阿凱", "風扇有轉但沒畫面"),
    ]
    result = _run(env, planner)

    assert len(env.asked) == 2 and set(env.asked[0][1]) == {"topic_1", "topic_2", "topic_3", "topic_4"}
    detail = env.plugin._decision_stats.state["decisions"][0]["recall_detail"]
    assert "（焦點，話題串 3）" in detail and "← #2 「阿傑」：我顯卡燒了（同一串）" in detail and "火鍋" not in detail
    prompt = next(kwargs["prompt"] for name, kwargs in calls if name == "llm.generate")
    assert "顯卡燒了" in prompt and "火鍋" not in prompt
    texts = [message["text"] for message in _load_adapter_module("src.emote").planner_messages(result["items"])]
    assert texts == ["我顯卡燒了", "風扇有轉但沒畫面"], "planner 只看焦點所在串"


def test_late_image_preview_is_preserved_for_topic_analysis(monkeypatch) -> None:
    env, _ = _setup(monkeypatch, [], {})
    env.plugin._inbound["s1"][alias(LATEST)]["preview_pending"] = True
    env.plugin._remember_card(LATEST, "", "Q" * 200)
    entry = env.plugin._inbound["s1"][alias(LATEST)]
    assert entry["preview_image"] == "Q" * 200
    env.plugin._remember_card(LATEST, "[链接预览: 釣魚活動]")
    window = [_msg(alias(LATEST), "小美", "看這個 https://x.com/post", 1010.0)]
    store = topics.new_store()
    first = _msg("first", "甲", "舊話題", 1000.0)
    topics.add_member(store, None, first, topics.topic_line(first, {}))
    assert entry["card"] == "[链接预览: 釣魚活動]"
    questions, _, images = topics.topic_questions(store, window, {id(window[0]): "1"}, {alias(LATEST): entry}, 1011.0)
    assert "釣魚活動" in questions["topic_1"]["instructions"]
    assert len(images) == 1 and images[0].endswith("Q" * 200)


def test_late_link_card_is_remembered_and_shown(monkeypatch) -> None:
    env, _ = _setup(monkeypatch, [], {})
    env.plugin._remember_card(LATEST, "[卡片: Suica 新角色是兔子]")
    assert env.plugin._inbound["s1"][alias(LATEST)]["card"] == "[卡片: Suica 新角色是兔子]"
    window = [_message_item(alias(LATEST), "小美", "https://x.com/abc")]
    messages = _load_adapter_module("src.emote").planner_messages(window)
    asyncio.run(env.plugin._wait_for_focus_content("s1", messages))  # 卡片已到，不用等


def test_topic_page_shows_thread_understanding_memory_and_current_settings(monkeypatch) -> None:
    split = _topics(topic_1="none", topic_2="none", topic_3="m2")
    understood = {"recall_understand": {"choice": "yes", "probabilities": {"yes": 0.9}}}
    env, _ = _setup(monkeypatch, [split, understood], {})
    planner = _planner()
    planner["items"][2:] = [_item(alias(FUNNY), "阿傑", "我顯卡燒了"), _item(alias(LAUGH), "海苔", "週六吃火鍋"),
                            _item(alias(LATEST), "阿凱", "風扇有轉但沒畫面")]
    _run(env, planner)
    page = asyncio.run(env.plugin.webui_decision())
    row = page["decisions"][0]
    assert row["topic"].startswith("串 ") and row["topic"].endswith(" 則") and row["understood"] == "懂 0.90"
    assert "筆" in row["memory"]
    assert set(page["current"]) == {"enabled", "base_url", "model", "context_messages"}


def test_image_waits_for_maibot_description_and_the_thread_gets_it(monkeypatch) -> None:
    # 2026-11-20 17:38 只有一張圖的訊息被當成「[圖片]」分進別串：等 MaiBot 識圖寫好描述再分
    env, _ = _setup(monkeypatch, [], {})
    plugin = env.plugin
    entry = plugin._inbound["s1"][alias(LATEST)]
    entry["image_hash"] = "h1"
    store = topics.new_store()
    plugin._topics["s1"] = store
    topics.add_member(store, None, _msg(alias(LATEST), "小美", "[圖片]", 1000.0), "[17:38] 「小美」：[圖片]")
    answers = iter(["", "", "律師們圍著一桌菜，標語寫肚子非常餓"])
    asked = []

    async def call_capability(name, **kwargs):
        asked.append((name, kwargs))
        return {"success": True, "description": next(answers)}

    real_sleep = asyncio.sleep

    async def fast_sleep(seconds):
        await real_sleep(0)

    monkeypatch.setattr(env.ctx, "call_capability", call_capability)
    monkeypatch.setattr(asyncio, "sleep", fast_sleep)
    window = [{**_msg(alias(LATEST), "小美", "[圖片]", 1000.0), "head": None}]
    asyncio.run(plugin._wait_for_focus_content("s1", window))
    assert asked == [("image.get_description", {"image_hash": "h1"})] * 3, "焦點那則等到描述好"
    assert topics.with_card(window[0], entry) == "[圖片：律師們圍著一桌菜，標語寫肚子非常餓]"
    item = store["topics"][1]
    assert item["items"][0]["text"] == "[圖片：律師們圍著一桌菜，標語寫肚子非常餓]" and "肚子非常餓" in item["lines"][0]

    # 描述還沒好的先不分，等 PENDING_SECONDS
    waiting = _msg("p", "阿華", "[圖片]", 1001.0)
    questions, _, _ = topics.topic_questions(store, [waiting], {id(waiting): "1"}, {"p": {"image_hash": "h2"}}, 1001.0)
    assert questions == {} and "p" not in store["of"]
