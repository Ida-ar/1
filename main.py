import json
import re
import subprocess
import time
import urllib.request

import keyboard
import pyautogui

from brain import Brain
from hands import Hands, classify_risk

try:
    from mail_connector import MailConnector
    from memory import Memory
    from voice import Voice
except ImportError as e:
    raise SystemExit(f"Отсутствует необходимый модуль: {e.name}. Нужны mail_connector.py, memory.py и voice.py.") from e

paused = False
MAX_TASK_STEPS = 4
TASK_TIMEOUT_SEC = 28.0

INSTANT_KEYS = {
    "volumemute": ("выключи звук", "без звука", "замуть", "мут"),
    "volumeup": ("сделай громче", "погромче", "прибавь звук"),
    "volumedown": ("сделай тише", "потише", "убавь звук"),
    "nexttrack": ("следующее видео", "следующий трек", "переключи трек"),
    "prevtrack": ("предыдущий трек", "прошлый трек", "назад трек"),
}

INSTANT_HOTKEYS = {
    ("win", "d"): ("рабочий стол", "на рабочий стол", "сверни все", "сверни всё"),
    ("win", "e"): ("открой проводник", "запусти проводник", "проводник"),
    ("ctrl", "w"): ("закрой вкладку", "закрыть вкладку"),
    ("alt", "left"): ("назад", "предыдущая страница"),
    ("alt", "f4"): ("закрой окно", "закрой это окно", "закрой программу"),
    ("alt", "tab"): ("переключи окно", "следующее окно", "альт таб"),
}

PC_TRIGGERS = (
    "открой",
    "открыть",
    "запусти",
    "запустить",
    "включи",
    "включить",
    "нажми",
    "жми",
    "кликни",
    "тыкни",
    "зайди",
    "зайти",
    "напиши",
    "напечатай",
    "введи",
    "посмотри",
    "глянь",
    "экран",
    "монитор",
    "проводник",
    "браузер",
    "прокрути",
    "листай",
    "найди",
    "переключись",
)


def _say(voice: Voice, text: str) -> None:
    print(f"Кай: {text}")
    try:
        voice.speak(text)
    except Exception:
        pass


def _has_word(text: str, *words: str) -> bool:
    return any(re.search(rf"(?<![\w]){re.escape(word)}(?![\w])", text) for word in words)


def _check_ollama_health(base_url: str) -> str:
    try:
        req = urllib.request.Request(f"{base_url.rstrip('/')}/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            models = [m.get("name", "") for m in data.get("models", []) if m.get("name")]
            if not models:
                return "Ollama жива, но моделей нет. Выполни `ollama pull qwen2.5:7b`."
            return ""
    except Exception as e:
        return f"Ollama недоступна ({base_url}): {e}"


def _extract_yt_query(text: str) -> str:
    cleaned = text.lower()
    cleaned = re.sub(
        r"\b(зайди|открой|включи|найди|покажи|в|на|мне|пожалуйста|youtube|ютуб|yt|видео|ролик|открытую|вкладку)\b",
        " ",
        cleaned,
    )
    return re.sub(r"\s+", " ", cleaned).strip()


def _get_browser_title_and_focus() -> tuple[bool, str]:
    script = (
        "$procs = @('chrome','msedge','brave','firefox','opera','vivaldi');"
        "$p = Get-Process | Where-Object { $procs -contains $_.ProcessName.ToLower() -and $_.MainWindowHandle -ne 0 -and $_.MainWindowTitle } | Select-Object -First 1;"
        "if ($p) { $ws = New-Object -ComObject WScript.Shell; $null = $ws.AppActivate($p.Id); Start-Sleep -Milliseconds 120; 'OK|' + $p.MainWindowTitle } else { 'NO|' }"
    )
    try:
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", script],
            creationflags=subprocess.CREATE_NO_WINDOW,
            text=True,
            errors="ignore",
        ).strip()
        ok, title = (out.split("|", 1) + [""])[:2]
        return ok == "OK", title
    except Exception:
        return False, ""


def _focus_tab_by_hint(hint: str = "") -> bool:
    ok, title = _get_browser_title_and_focus()
    if not ok:
        return False
    h = (hint or "").lower().strip()
    if h and h in title.lower():
        return True
    original_title = title
    for _ in range(12):
        pyautogui.hotkey("ctrl", "tab")
        time.sleep(0.18)
        ok, current_title = _get_browser_title_and_focus()
        if not ok:
            return False
        if h:
            if h in current_title.lower():
                return True
        elif current_title != original_title:
            return True
    return False


def handle_mail(text: str, brain: Brain, mail: MailConnector, voice: Voice, memory: Memory) -> bool:
    low = text.lower()
    if not any(k in low for k in ("почт", "письм", "gmail", "mail")):
        return False

    unseen = "нов" in low
    items, err = mail.fetch_recent(limit=5, unseen_only=unseen)
    if err:
        _say(voice, err)
        return True
    if not items:
        msg = "Новых писем нет." if unseen else "Ящик пуст."
        _say(voice, msg)
        return True

    lines = [f"- {it.sender} | {it.subject} | {it.date}" for it in items]
    summary = brain.summarize_emails("\n".join(lines))
    _say(voice, summary)
    memory.record_task(text, "done", summary[:200])
    return True


def deterministic_intent(
    text: str,
    hands: Hands,
    voice: Voice,
    brain: Brain,
    mail: MailConnector,
    memory: Memory,
) -> bool:
    stripped_text = text.strip()
    low = stripped_text.lower()

    if low.startswith("запомни "):
        fact = stripped_text[8:].strip()
        if memory.remember_fact(fact):
            _say(voice, f"Запомнил: {fact}")
        else:
            _say(voice, "Не сохранил: пусто или похоже на секрет.")
        return True

    if handle_mail(text, brain, mail, voice, memory):
        return True

    has_yt_word = _has_word(low, "ютуб", "youtube", "yt")
    has_vk_word = _has_word(low, "вк", "вконтакте", "vk")

    if any(k in low for k in ("открытую вклад", "вкладку youtube", "вкладку ютуб", "переключи вклад")):
        hint = "youtube" if has_yt_word else ("vk" if has_vk_word else "")
        if _focus_tab_by_hint(hint):
            print(f"[ИНСТРУМЕНТ] -> tab_cycle({hint or 'any'})")
            _say(voice, "Переключил вкладку.")
        else:
            print(f"[ИНСТРУМЕНТ] -> tab_cycle_miss({hint or 'any'})")
            _say(voice, "Не нашёл нужную вкладку в заголовке окна.")
        return True

    wants_close = any(k in low for k in ("закрой", "закрыть", "убери", "прибей", "выруби вклад"))
    if wants_close and (has_yt_word or has_vk_word or any(k in low for k in ("вкладк", "браузер", "окно"))):
        if not hands.focus_window():
            _say(voice, "Не нашёл браузер для закрытия.")
            return True
        hotkey = ("alt", "f4") if ("окно" in low or "браузер" in low) else ("ctrl", "w")
        result = hands.execute({"action": "hotkey", "keys": list(hotkey)})
        print(f"[ИНСТРУМЕНТ] -> close({'+'.join(hotkey)}): {result}")
        if result.startswith("err("):
            _say(voice, result)
        elif hands.last_action_verified:
            _say(voice, "Закрыл активную вкладку." if hotkey == ("ctrl", "w") else "Закрыл окно.")
        else:
            _say(voice, "Команда отправлена, но результат не подтверждён.")
        return True

    wants_music = any(k in low for k in ("музык", "трек", "песн", "плей", "аудио"))
    wants_switch = any(k in low for k in ("переключи", "следующ", "дальше", "скип", "next"))
    if wants_switch and (wants_music or has_vk_word):
        res = hands.media_key("nexttrack")
        print(f"[ИНСТРУМЕНТ] -> {res}")
        _say(voice, "Переключил трек." if "changed" in res else "Нажал следующий трек.")
        return True

    if any(k in low for k in ("на паузу", "поставь паузу", "останови видео", "останови музыку", "стоп трек")):
        res = hands.media_key("playpause")
        print(f"[ИНСТРУМЕНТ] -> {res}")
        _say(voice, "Поставил на паузу." if "changed" in res else "Нажал паузу, проверь плеер.")
        return True

    if has_vk_word and not has_yt_word and wants_music:
        if hands.active_url != "https://vk.com/audio":
            nav = hands.navigate("https://vk.com/audio")
        else:
            focused = hands.focus_window()
            nav = "focused(https://vk.com/audio)" if focused else "err(не удалось сфокусировать ВК)"
        print(f"[ИНСТРУМЕНТ] -> {nav}")
        if nav.startswith("err(") or (nav.startswith("navigate(") and not hands.last_action_verified):
            _say(voice, "Не удалось открыть аудио ВК, воспроизведение не запускал.")
            memory.record_task(text, "failed", nav)
            return True
        time.sleep(1.0)
        res = hands.media_key("playpause")
        print(f"[ИНСТРУМЕНТ] -> {res}")
        _say(
            voice,
            "Открыл аудио ВК и запустил воспроизведение."
            if "changed" in res
            else "Открыл аудио ВК и нажал плей; если трек не стартанул, проверь авторизацию.",
        )
        memory.record_task(text, "partial" if "unchanged" in res else "done", f"{nav}; {res}")
        return True

    if wants_music and any(k in low for k in ("включи", "вруби", "запусти", "нажми play", "жми плей")):
        res = hands.media_key("playpause")
        print(f"[ИНСТРУМЕНТ] -> {res}")
        _say(voice, "Нажал воспроизведение." if "changed" in res else "Нажал плей, но кадр не изменился.")
        return True

    if has_vk_word and not has_yt_word and (
        any(k in low for k in ("переключись", "открой", "зайди")) or low in {"вк", "вконтакте", "vk"}
    ):
        res = hands.navigate("https://vk.com")
        print(f"[ИНСТРУМЕНТ] -> {res}")
        _say(voice, "Открыл ВК." if not res.startswith("err(") else res)
        return True

    if any(k in low for k in ("главную", "на главную", "в главную")) and (has_yt_word or "youtube" in hands.active_url):
        res = hands.navigate("https://www.youtube.com/")
        print(f"[ИНСТРУМЕНТ] -> {res}")
        _say(voice, "Открыл главную YouTube." if not res.startswith("err(") else res)
        return True

    if has_yt_word and not wants_close:
        query = _extract_yt_query(stripped_text)
        if query:
            res = hands.youtube_search(query)
            print(f"[ИНСТРУМЕНТ] -> {res}")
            _say(voice, f"Открыл YouTube по запросу: {query}." if not res.startswith("err(") else res)
        else:
            res = hands.navigate("https://www.youtube.com/")
            print(f"[ИНСТРУМЕНТ] -> {res}")
            _say(voice, "Открыл YouTube." if not res.startswith("err(") else res)
        return True

    if low.startswith("открой сайт "):
        domain = re.sub(r"^открой\s+сайт\s+", "", stripped_text, count=1, flags=re.IGNORECASE).strip()
        url = domain if domain.lower().startswith(("http://", "https://")) else f"https://{domain}"
        res = hands.navigate(url)
        _say(voice, f"Открыл {url}." if not res.startswith("err(") else res)
        return True

    for key, phrases in INSTANT_KEYS.items():
        if any(p in low for p in phrases):
            res = hands.media_key(key)
            print(f"[РЕФЛЕКС] -> {res}")
            _say(voice, res if res.startswith("err(") else "Готово.")
            return True

    for keys, phrases in INSTANT_HOTKEYS.items():
        if any(p in low for p in phrases):
            result = hands.execute({"action": "hotkey", "keys": list(keys)})
            print(f"[РЕФЛЕКС] -> {'+'.join(keys)}: {result}")
            if result.startswith("err("):
                _say(voice, result)
            else:
                _say(voice, "Готово." if hands.last_action_verified else "Команда отправлена, результат не подтверждён.")
            return True

    return False


def is_pc_command(text: str) -> bool:
    low = text.lower().strip()
    if any(k in low for k in ("выключи компьютер", "выключи пк", "перезагрузи компьютер", "shutdown")):
        return True
    if low in ("выключи", "выключить", "выруби"):
        return False
    return any(t in low for t in PC_TRIGGERS)


def _action_sig(action: dict) -> str:
    act = str(action.get("action", "")).lower()
    try:
        if act == "click_id":
            return f"id:{action.get('id')}"
        if act == "click":
            x = round(float(action.get("x", 0)) / 32)
            y = round(float(action.get("y", 0)) / 32)
            return f"xy:{x}:{y}"
        if act == "scroll":
            return f"scroll:{action.get('direction')}:{action.get('amount', 3)}"
        if act == "hotkey":
            return f"hotkey:{'+'.join(str(k) for k in action.get('keys', []))}"
        if act == "type":
            return f"type:{str(action.get('text', ''))[:80]}:{bool(action.get('enter'))}"
        return f"{act}:{action.get('url') or action.get('key') or action.get('text')}"
    except Exception:
        return f"{act}:{json.dumps(action, ensure_ascii=False, sort_keys=True, default=str)}"


def run_pc_task(
    goal: str,
    brain: Brain,
    hands: Hands,
    voice: Voice,
    memory: Memory,
    session_history: list[dict[str, str]],
) -> None:
    global paused

    if hands.is_anticheat_running():
        msg = "Обнаружен античит — руки заблокированы."
        session_history.append({"role": "assistant", "content": msg})
        _say(voice, msg)
        return

    health_err = _check_ollama_health(brain.base_url)
    if health_err:
        session_history.append({"role": "assistant", "content": health_err})
        _say(voice, health_err)
        return

    facts_summary = "; ".join(f["content"] for f in memory.list_facts(limit=5))
    plan = brain.plan_task(goal, facts_summary)
    print(f"[PLAN] risk={plan['risk']} vision={plan['needs_vision']} steps={plan['steps']}")

    if plan.get("error"):
        msg = str(plan["error"])
        session_history.append({"role": "assistant", "content": msg})
        memory.record_task(goal, "blocked", msg)
        _say(voice, msg)
        return

    if plan["risk"] == "high":
        msg = "Отказано: задача помечена как высокий риск."
        session_history.append({"role": "assistant", "content": msg})
        memory.record_task(goal, "blocked", msg)
        _say(voice, msg)
        return

    hands.last_click = None
    step_log: list[str] = []
    seen_sigs: dict[str, int] = {}
    verified_actions = 0
    started_at = time.monotonic()

    for step in range(1, MAX_TASK_STEPS + 1):
        if paused:
            _say(voice, "Задача поставлена на паузу.")
            return
        if (time.monotonic() - started_at) > TASK_TIMEOUT_SEC:
            msg = "Тайм-аут задачи; останавливаюсь."
            session_history.append({"role": "assistant", "content": msg})
            memory.record_task(goal, "timeout", msg)
            _say(voice, msg)
            return

        try:
            shot = hands.take_screenshot_b64()
            action = brain.decide_pc_action(goal, shot, step_log, hands.get_ui_summary())
        except Exception as e:
            msg = f"Не удалось получить следующее действие: {type(e).__name__}: {e}"
            session_history.append({"role": "assistant", "content": msg})
            memory.record_task(goal, "failed", msg[:200])
            _say(voice, msg)
            return
        print(f"  [{step}] {action}")

        if not isinstance(action, dict):
            msg = "Vision вернул действие в неверном формате."
            memory.record_task(goal, "failed", msg)
            _say(voice, msg)
            return

        act = str(action.get("action", "")).strip().lower()
        if act == "done":
            success = action.get("success") is True
            reply = str(action.get("reply", "")).strip() or "Задача не выполнена."
            if success and (not step_log or verified_actions == 0 or not hands.last_action_verified):
                reply = "Не подтвердил выполнение: результат не подтверждён экраном."
                success = False
            session_history.append({"role": "assistant", "content": reply})
            memory.add("assistant", reply)
            memory.record_task(goal, "done" if success else "failed", reply[:200])
            _say(voice, reply)
            return

        if classify_risk(act, action) == "high":
            msg = f"Отказано: опасное действие {act}."
            session_history.append({"role": "assistant", "content": msg})
            memory.record_task(goal, "blocked", msg)
            _say(voice, msg)
            return

        sig = _action_sig(action)
        seen_sigs[sig] = seen_sigs.get(sig, 0) + 1
        if seen_sigs[sig] >= 2:
            msg = f"Остановился: повтор шага {sig} без результата."
            session_history.append({"role": "assistant", "content": msg})
            memory.record_task(goal, "loop_stopped", msg)
            _say(voice, msg)
            return

        result = hands.execute(action)
        step_log.append(result)
        if hands.last_action_verified:
            verified_actions += 1
        if result.startswith("err("):
            session_history.append({"role": "assistant", "content": result})
            memory.record_task(goal, "failed", result[:200])
            _say(voice, result)
            return
        time.sleep(0.1)

    msg = f"Остановился после лимита в {MAX_TASK_STEPS} шагов; результат не подтверждён."
    session_history.append({"role": "assistant", "content": msg})
    memory.record_task(goal, "step_limit", msg)
    _say(voice, msg)


def main() -> None:
    global paused

    memory = Memory()
    brain = Brain()
    hands = Hands()
    mail = MailConnector()
    voice = Voice()
    session_history = memory.get_recent()

    def toggle_pause() -> None:
        global paused
        paused = not paused
        try:
            voice.stop_speaking()
        except Exception:
            pass
        print(f"\n[СИСТЕМА] {'ПАУЗА' if paused else 'АКТИВЕН'}")

    keyboard.add_hotkey("ctrl+alt+f12", toggle_pause)
    print(f"\nКай v5.5 (Ollama text={brain.text_model}, vision={brain.vision_model}); Ctrl+Alt+F12 — пауза\n")
    _say(voice, "На связи.")

    try:
        while True:
            if paused:
                time.sleep(0.15)
                continue
            try:
                user_text = voice.listen()
                if not user_text or paused:
                    continue
                print(f"Ты: {user_text}")
                memory.add("user", user_text)
                session_history.append({"role": "user", "content": user_text})
                session_history = session_history[-24:]

                if deterministic_intent(user_text, hands, voice, brain, mail, memory):
                    continue
                if is_pc_command(user_text):
                    run_pc_task(user_text, brain, hands, voice, memory, session_history)
                    continue

                health_err = _check_ollama_health(brain.base_url)
                if health_err:
                    _say(voice, health_err)
                    continue

                facts = "; ".join(f["content"] for f in memory.list_facts(limit=5))
                reply = brain.think(session_history[-12:], extra_context=facts)
                print(f"Кай: {reply}")
                memory.add("assistant", reply)
                session_history.append({"role": "assistant", "content": reply})
                _say(voice, reply)
            except KeyboardInterrupt:
                print("\nВыход...")
                break
            except Exception as e:
                print(f"[Ошибка] {type(e).__name__}: {e}")
                time.sleep(0.2)
    finally:
        try:
            keyboard.unhook_all()
        except Exception:
            pass


if __name__ == "__main__":
    main()
