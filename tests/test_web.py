"""
Web layer tests — parsers and summarisation.

No network: DuckDuckGo HTML parsing is tested against a fixture that mirrors
the real markup (both the `html.` and `lite.` flavours), and the summariser is
tested with a stub model plus its no-LLM fallback.
"""

import pytest

from backend import web


# ---------------------------------------------------------------------------
# DuckDuckGo HTML parsing
# ---------------------------------------------------------------------------

DDG_HTML = """
<html><body>
<div class="result results_links results_links_deep web-result ">
  <div class="links_main links_deep result__body">
    <h2 class="result__title">
      <a rel="nofollow" class="result__a"
         href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fai-leader&amp;rut=abc">
         The Current State of AI &amp; Who Leads
      </a>
    </h2>
    <a class="result__snippet" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fai-leader">
      A rundown of the leading AI models and labs as of this year.
    </a>
  </div>
</div>
<div class="result results_links results_links_deep web-result ">
  <div class="links_main links_deep result__body">
    <h2 class="result__title">
      <a rel="nofollow" class="result__a" href="https://second.example.org/bench">Benchmarks</a>
    </h2>
    <a class="result__snippet" href="https://second.example.org/bench">
      Head-to-head benchmark numbers for current frontier models.
    </a>
  </div>
</div>
</body></html>
"""

DDG_LITE = """
<html><body><table>
<tr><td><a rel="nofollow" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Flite.example.com%2Fone"
       class='result-link'>Lite Result One</a></td></tr>
<tr><td class='result-snippet'>The first lite snippet.</td></tr>
</table></body></html>
"""


def test_parses_modern_ddg_markup():
    results = web.parse_ddg_html(DDG_HTML)
    assert len(results) == 2
    assert results[0].title == "The Current State of AI & Who Leads"
    assert results[0].url == "https://example.com/ai-leader"
    assert "leading AI models" in results[0].snippet
    assert results[1].url == "https://second.example.org/bench"


def test_parses_lite_markup():
    results = web.parse_ddg_html(DDG_LITE)
    assert len(results) == 1
    assert results[0].title == "Lite Result One"
    assert results[0].url == "https://lite.example.com/one"
    assert results[0].snippet == "The first lite snippet."


def test_unwraps_ddg_redirects():
    assert (
        web._unwrap_redirect("//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fx&rut=1")
        == "https://example.com/x"
    )
    assert web._unwrap_redirect("https://plain.example.com/y") == "https://plain.example.com/y"


def test_parser_survives_junk_without_raising():
    assert web.parse_ddg_html("") == []
    assert web.parse_ddg_html("<html><body><p>nothing here</p></body></html>") == []


def test_result_limit_is_respected():
    many = DDG_HTML * 5
    assert len(web.parse_ddg_html(many, limit=3)) <= 3


# ---------------------------------------------------------------------------
# Page text extraction
# ---------------------------------------------------------------------------


def test_html_to_text_drops_scripts_and_markup():
    page = """
    <html><head><title>x</title><script>var evil = 1;</script></head>
    <body><h1>Title</h1><p>First para.</p><style>.a{}</style>
    <p>Second para.</p></body></html>
    """
    text = web.html_to_text(page)
    assert "First para." in text
    assert "Second para." in text
    assert "evil" not in text
    assert "<" not in text


# ---------------------------------------------------------------------------
# Summarisation
# ---------------------------------------------------------------------------


class _FakeOllama:
    def __init__(self, text="", raises=False):
        self.text, self.raises = text, raises
        self.prompts = []

    def generate(self, prompt):
        self.prompts.append(prompt)
        if self.raises:
            raise RuntimeError("ollama offline")
        return self.text


RESULTS = [
    web.Result("AI Weekly", "https://a.example", "GPT-5 leads most benchmarks this year."),
    web.Result("Benchmarks", "https://b.example", "Claude and Gemini are close behind."),
]


def test_answer_uses_the_model_with_grounding_context():
    ollama = _FakeOllama("GPT-5 is currently regarded as the strongest model.")
    out = web.answer("what's the best current ai", RESULTS, ollama)
    assert out["source"] == "ollama"
    assert out["grounded"] is True
    assert "GPT-5" in out["text"]
    # The retrieved snippets must be in the prompt — no answering from memory.
    assert "GPT-5 leads most benchmarks" in ollama.prompts[0]


def test_answer_strips_a_leading_answer_label():
    out = web.answer("q", RESULTS, _FakeOllama("Answer: It is GPT-5."))
    assert out["text"] == "It is GPT-5."


def test_answer_falls_back_to_snippets_when_model_is_down():
    out = web.answer("q", RESULTS, _FakeOllama(raises=True))
    assert out["source"] == "snippets"
    assert "GPT-5 leads most benchmarks" in out["text"]


def test_answer_without_a_model_still_reports():
    out = web.answer("q", RESULTS, None)
    assert out["source"] == "snippets"
    assert out["grounded"] is True


def test_answer_with_no_results_is_empty():
    out = web.answer("q", [], None)
    assert out["text"] == ""
    assert out["grounded"] is False


# ---------------------------------------------------------------------------
# Offline / disabled behaviour
# ---------------------------------------------------------------------------


def test_search_returns_empty_when_web_disabled(monkeypatch):
    monkeypatch.setattr(web, "WEB_ENABLED", False)
    assert web.search("anything") == []


def test_search_returns_empty_when_provider_fails(monkeypatch):
    monkeypatch.setattr(web, "WEB_ENABLED", True)
    monkeypatch.setattr(web, "SEARX_URL", "")

    def boom(url, timeout=10):
        raise OSError("no route to host")

    monkeypatch.setattr(web, "_http_get", boom)
    assert web.search("anything") == []


def test_search_uses_searx_when_configured(monkeypatch):
    monkeypatch.setattr(web, "WEB_ENABLED", True)
    monkeypatch.setattr(web, "SEARX_URL", "http://localhost:8888")
    monkeypatch.setattr(
        web, "_http_get",
        lambda url, timeout=10: '{"results":[{"title":"T","url":"https://s.example","content":"C"}]}',
    )
    results = web.search("q")
    assert results[0].title == "T"
    assert results[0].snippet == "C"
