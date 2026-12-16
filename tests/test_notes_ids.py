import pytest

from taskmem.core import ids, links, notes
from taskmem.core.errors import TmError


def test_roundtrip_keeps_body_and_strings():
    text = ("---\ntmv: 1\ncreated: 2026-11-20T07:30:00Z\nlast_used: 2026-11-20\ntitle: \"Ąžuolas\"\n---\n"
            "Body\n\n- [[x]]\n")
    n = notes.parse(text)
    assert n.meta["created"] == "2026-11-20T07:30:00Z" and n.meta["last_used"] == "2026-11-20"
    again = notes.parse(notes.serialize(n.meta, n.body))
    assert again.meta == n.meta and again.body == n.body


def test_no_frontmatter():
    n = notes.parse("# Design\n")
    assert not n.has_frontmatter and n.meta == {}


def test_unterminated_frontmatter():
    with pytest.raises(notes.FrontmatterError):
        notes.parse("---\na: 1\n")


def test_slug_and_basename():
    assert ids.slugify("Naudok DEV kodo pakeitimams – ąčęėįšųūž ł") == "naudok-dev-kodo-pakeitimams-aceeisuuz-l"
    assert len(ids.slugify("x" * 100)) == 48
    b = ids.make_basename("fact", "Use DEV", "k3qz7a")
    assert b == "fact-use-dev-k3qz7a" and ids.parse_basename(b) == ("fact", "use-dev", "k3qz7a")
    assert ids.make_basename("summary", "a", "aaaaaa").startswith("sum-")


def test_new_id():
    for _ in range(50):
        assert ids.ID_RE.match(ids.new_id())


@pytest.mark.parametrize("title", ["N1 #109", "a/b", "x:y", " lead", "trail.", "", "a|b", "50%"])
def test_bad_titles(title):
    with pytest.raises(TmError) as e:
        ids.check_title(title)
    assert e.value.code == "E_SCHEMA"


def test_good_title():
    assert ids.check_title("N1 užbaigti 109–111") == "N1 užbaigti 109–111"


def test_links():
    assert links.target("[[Projects/Core/Core]]") == "Core"
    assert links.target("[[zz-probe|ZZ probe]]") == "zz-probe"
    assert links.target("not a link") is None
    assert links.body_links("a [[x]] b [[y|Y]] [[z#h]]") == ["x", "y", "z"]
