"""M58-A2/A3: no fixed figure in the 业务全景 page or its text file, and none of the words the page must not
use. The only digits allowed are the rule figures and the date below (listed for the product owner)."""

import json
import re
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "apps" / "web" / "src"
RULE_FIGURES = ["12 月 1 日", "12 月 2 日", "22.5 万项", "2 道题"]  # the as-of date, in the section 5 lead and the graph line
BANNED = ["说法条数", "Fabric", "Atlas", "fabric_", "atlas_", "watch_id", "payload", "verdict", "PostgreSQL", "FastAPI", "Vue",
          "架构", "模块", "接口", "服务名"]


def texts(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for k, v in node.items():
            yield from texts(v)
    elif isinstance(node, list):
        for v in node:
            yield from texts(v)


def test_text_file_has_no_figures_but_the_listed_rule_ones():
    # section 4 quotes one registered trial's own record (dates, counts) with its link: a record, not a statistic
    doc = json.loads((WEB / "content" / "overview.json").read_text(encoding="utf-8"))
    text = " ".join(texts({k: v for k, v in doc.items() if k != "s4"}))
    for ok in RULE_FIGURES:
        assert ok in text
        text = text.replace(ok, "")
    assert not re.search(r"\d", text), re.findall(r".{0,10}\d.{0,10}", text)


def test_text_file_has_no_module_numbers_or_architecture_words():
    text = " ".join(texts(json.loads((WEB / "content" / "overview.json").read_text(encoding="utf-8"))))
    assert not re.search(r"\bM\d+", text)
    for word in BANNED:
        assert word not in text, word


def test_page_code_has_no_fixed_figures():
    code = (WEB / "pages" / "OverviewPage.vue").read_text(encoding="utf-8")
    template = code.split("<template>")[1].split("</template>")[0]
    visible = re.sub(r"<[^>]+>|\{\{[^}]*\}\}", " ", template)  # tag text only, not attributes or expressions
    assert not re.search(r"\d", visible), re.findall(r".{0,10}\d.{0,10}", visible)
    script = code.split("<script setup lang=\"ts\">")[1].split("</script>")[0]
    # literals other than 0 (an empty total) and 1 (an array index) would be a number made up in code
    assert not re.findall(r"(?<![\w.\"'-])[2-9]\d*(?![\w\"'])", re.sub(r"//.*|\"[^\"]*\"", "", script))


def test_section_4_has_no_card_word_and_only_the_trial_record_figures():
    doc = json.loads((WEB / "content" / "overview.json").read_text(encoding="utf-8"))
    # the part that appears only when the trial has a ready card is the one place the word may be used
    part1 = {k: v for k, v in doc["s4"]["part1"].items() if k != "card"}
    text = " ".join(texts({**doc["s4"], "part1": part1}))
    assert "卡" not in text and "1003" not in text
    assert set(re.findall(r"NCT\d+", text)) == {"NCT07028268"}
