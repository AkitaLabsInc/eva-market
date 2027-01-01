"""Tests for the stdlib YAML subset parser (yaml_dsl.py)."""

from __future__ import annotations

import pytest

from conftest import submodule


@pytest.fixture(scope="module")
def yaml_dsl():
    return submodule("yaml_dsl")


def test_scalars_and_comments(yaml_dsl):
    doc = yaml_dsl.parse_yaml(
        """
        # a comment
        name: ma_cross        # trailing comment
        version: 1
        ratio: 0.5
        negative: -3
        sci: 1e-3
        enabled: true
        disabled: false
        nothing: null
        tilde: ~
        quoted: "hello # not a comment"
        single: 'it''s fine'
        url: https://example.com/path?a=1
        """
    )
    assert doc["name"] == "ma_cross"
    assert doc["version"] == 1 and isinstance(doc["version"], int)
    assert doc["ratio"] == 0.5
    assert doc["negative"] == -3
    assert doc["sci"] == pytest.approx(0.001)
    assert doc["enabled"] is True and doc["disabled"] is False
    assert doc["nothing"] is None and doc["tilde"] is None
    assert doc["quoted"] == "hello # not a comment"
    assert doc["single"] == "it's fine"
    assert doc["url"] == "https://example.com/path?a=1"


def test_nested_mapping_and_sequences(yaml_dsl):
    doc = yaml_dsl.parse_yaml(
        """
        indicators:
          fast:
            type: sma
            period: 20
          slow: {type: sma, period: 50}
        entry:
          all:
            - {left: fast, op: ">", right: slow}
            - left: slow
              op: "<"
              value: 100
        empty:
        list:
          - one
          - 2
          - 3.5
          - true
        """
    )
    assert doc["indicators"]["fast"] == {"type": "sma", "period": 20}
    assert doc["indicators"]["slow"] == {"type": "sma", "period": 50}
    assert doc["entry"]["all"][0] == {"left": "fast", "op": ">", "right": "slow"}
    assert doc["entry"]["all"][1] == {"left": "slow", "op": "<", "value": 100}
    assert doc["empty"] is None
    assert doc["list"] == ["one", 2, 3.5, True]


def test_sequence_of_mappings(yaml_dsl):
    doc = yaml_dsl.parse_yaml(
        """
        steps:
          - name: first
            period: 10
            tags: [a, b]
          - name: second
            nested:
              - x: 1
                y: 2
              - plain
        """
    )
    assert doc["steps"][0] == {"name": "first", "period": 10, "tags": ["a", "b"]}
    assert doc["steps"][1]["name"] == "second"
    assert doc["steps"][1]["nested"] == [{"x": 1, "y": 2}, "plain"]


def test_document_markers_and_crlf(yaml_dsl):
    doc = yaml_dsl.parse_yaml("---\r\nname: x\r\nvalue: 2\r\n...\r\n")
    assert doc == {"name": "x", "value": 2}


def test_flow_nesting_and_empty_collections(yaml_dsl):
    doc = yaml_dsl.parse_yaml('a: [1, [2, 3], {k: "v", n: 4}]\nb: {}\nc: []\nd: {x: [true, null]}\n')
    assert doc["a"] == [1, [2, 3], {"k": "v", "n": 4}]
    assert doc["b"] == {} and doc["c"] == []
    assert doc["d"] == {"x": [True, None]}


def test_quoted_string_escapes(yaml_dsl):
    doc = yaml_dsl.parse_yaml('a: "line\\nnext\\t\\"q\\" \\u00e9"\nb: \'single\'\n')
    assert doc["a"] == 'line\nnext\t"q" é'
    assert doc["b"] == "single"


@pytest.mark.parametrize(
    "text, fragment",
    [
        ("a:\n\tb: 1\n", "tabs"),
        ("a: &anchor 1\n", "anchors"),
        ("a: *alias\n", "anchors"),
        ("a: !!str 1\n", "tags"),
        ("a: |\n  block\n", "block scalars"),
        ("a: >\n  folded\n", "block scalars"),
        ("a: 1\na: 2\n", "duplicate key"),
        ("a:\n    b: 1\n  c: 2\n", "indentation"),
        ('a: "unterminated\n', "unterminated"),
        ("a: [1, 2\n", "flow"),
        ("a: {k: 1\n", "flow"),
        ("just a line without colon\n", "expected 'key: value'"),
        ("a: 1\n- item\n", "sequence"),
        ("", "empty YAML"),
    ],
)
def test_rejected_yaml_raises_with_line_context(yaml_dsl, text, fragment):
    with pytest.raises(yaml_dsl.YamlDslError) as excinfo:
        yaml_dsl.parse_yaml(text)
    assert fragment.lower() in str(excinfo.value).lower()


def test_error_mentions_line_number(yaml_dsl):
    with pytest.raises(yaml_dsl.YamlDslError) as excinfo:
        yaml_dsl.parse_yaml("a: 1\nb: [1,\nc: 3\n")
    assert "line 2" in str(excinfo.value)


def test_templates_parse_with_the_subset_parser(yaml_dsl):
    templates = submodule("templates")
    for template in templates.TEMPLATES:
        doc = yaml_dsl.parse_yaml(template["yaml"])
        assert isinstance(doc, dict)
        assert doc["name"] == template["name"]
        assert "entry" in doc
