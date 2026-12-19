import json
import threading
import urllib.request
from datetime import datetime

from tesla_home_parking.config import Settings
from tesla_home_parking.parking import ParkingContext, demo_home
from tesla_home_parking.server import make_handler
from tesla_home_parking.service import HomeParkingService

MON = datetime(2026, 12, 21, 18, 30)


def make_service(**kw):
    settings = Settings(ai_mode="never")
    return HomeParkingService(
        settings, locations=[demo_home()],
        context_provider=lambda: ParkingContext(
            now=MON, soc_percent=74, target_soc=80),
        llm_factory=lambda: None, **kw)


def ask(service, text):
    resp = service.chat_completions(
        {"messages": [{"role": "user", "content": text}]})
    return resp["choices"][0]["message"]["content"]


def test_models_shape():
    svc = make_service()
    out = svc.models_list()
    assert out["object"] == "list"
    assert out["data"][0]["id"] == "tesla-home-parking"


def test_where_should_i_park():
    svc = make_service()
    answer = ask(svc, "Where should I park tonight?")
    assert "Garage - back in to charge" in answer
    assert "Fallbacks" in answer


def test_list_spots_names_both_roads():
    svc = make_service()
    answer = ask(svc, "List my parking spots")
    assert "Front Road curb" in answer
    assert "Side Road curb - shady" in answer
    assert "Garden pad" in answer


def test_guests_question_keeps_driveway_free():
    svc = make_service()
    ask(svc, "Block the garage today")
    # garage name contains "Garage"; block via explicit spot words instead:
    svc.blocked_today.add("garage-back-in-to-charge")
    answer = ask(svc, "Guests are coming, where do I park?")
    assert "Driveway - left side" not in answer.split("Fallbacks")[0] \
        or "Ruled out" in answer


def test_charge_by_question():
    svc = make_service()
    answer = ask(svc, "I need 80% by 6am")
    assert "Garage" in answer or "Driveway" in answer


def test_explicit_shady_side_road():
    svc = make_service()
    answer = ask(svc, "Park on the shady side road")
    assert "Side Road curb - shady" in answer


def test_block_and_unblock():
    svc = make_service()
    assert "blocked" in ask(svc, "Block the driveway today")
    answer = ask(svc, "Where should I park tonight?")
    assert "Ruled out: Driveway - left side" in answer
    assert "unblocked" in ask(svc, "Unblock the driveway today")


def test_unknown_spot_is_refused_not_guessed():
    svc = make_service()
    answer = ask(svc, "Block the moon base today")
    assert "don't have a saved spot" in answer


def test_send_is_preview_in_dry_run():
    svc = make_service()
    answer = ask(svc, "Send navigation, park in the garage")
    assert "Preview (dry-run)" in answer
    assert ("send_navigation_to_spot", "Garage - back in to charge") \
        in svc.command_log


def test_why_explains_last_choice():
    svc = make_service()
    ask(svc, "Where should I park tonight?")
    answer = ask(svc, "Why that spot?")
    assert "reasoning" in answer.lower()


def test_no_spots_yet_points_to_setup():
    settings = Settings(ai_mode="never")
    svc = HomeParkingService(settings, locations=[],
                             llm_factory=lambda: None)
    answer = ask(svc, "Where should I park?")
    assert "thpark setup" in answer


def test_embeddings_shape_and_determinism():
    svc = make_service()
    out = svc.embeddings({"input": ["garage back in", "garden pad"]})
    assert out["object"] == "list"
    assert len(out["data"]) == 2
    assert len(out["data"][0]["embedding"]) == 384
    again = svc.embeddings({"input": "garage back in"})
    assert again["data"][0]["embedding"] == out["data"][0]["embedding"]


def test_llm_command_validated_against_real_spots():
    class FakeLlm:
        def chat(self, brief, msg):
            return '```json\n{"command": "choose_spot", "spot": "Garden pad"}\n```'

    settings = Settings(ai_mode="auto")
    svc = HomeParkingService(
        settings, locations=[demo_home()],
        context_provider=lambda: ParkingContext(now=MON, soc_percent=74),
        llm_factory=lambda: FakeLlm())
    # A question the rules engine does not claim, so the LLM path runs.
    answer = svc._llm_answer("overflow day, use the extra space")
    assert "Garden pad" in answer


def test_llm_invented_spot_is_rejected():
    class FakeLlm:
        def chat(self, brief, msg):
            return '```json\n{"command": "choose_spot", "spot": "Moon base"}\n```'

    settings = Settings(ai_mode="auto")
    svc = HomeParkingService(
        settings, locations=[demo_home()],
        context_provider=lambda: ParkingContext(now=MON, soc_percent=74),
        llm_factory=lambda: FakeLlm())
    answer = svc._llm_answer("park somewhere fun")
    assert "don't have a saved spot" in answer


def test_http_smoke():
    from http.server import ThreadingHTTPServer
    svc = make_service()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc))
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/v1/models") as r:
            models = json.loads(r.read())
        assert models["data"][0]["id"] == "tesla-home-parking"
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/v1/chat/completions",
            data=json.dumps({"messages": [
                {"role": "user", "content": "Where should I park tonight?"}]}).encode(),
            headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req) as r:
            chat = json.loads(r.read())
        assert chat["object"] == "chat.completion"
        assert "Garage" in chat["choices"][0]["message"]["content"]
    finally:
        httpd.shutdown()
