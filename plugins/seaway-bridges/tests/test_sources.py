"""Parser and normalisation tests against the saved HTML fixtures (offline)."""

from __future__ import annotations

import pytest

from conftest import group_html, submodule

LEGACY_CARD = """
<table cellpadding="3" bgcolor="#009900" id="grey_box">
  <tbody><tr>
    <td width="13%"><img src="/assets/images/{signal}.gif" alt="" height="50"></td>
    <td width="54%">
      <p><span class="lgtextblack">{name}</span><br></p>
      {status}
      {extra}
    </td>
  </tr></tbody>
</table>
"""


def legacy_table(name: str, signal: str = "green", status: str | None = None,
                 extra: str = "") -> str:
    status_html = f'<p><span id="status">{status}</span></p>' if status is not None else ""
    return LEGACY_CARD.format(signal=signal, name=name, status=status_html, extra=extra)


def card_item(name: str, status: str, lifts: list[str] | None = None) -> str:
    lift_html = "".join(f'<p class="item-data">{text}</p>' for text in (lifts or []))
    return (
        '<div class="bridge-item">'
        '<div class="item-title-banner" style="background-color: #C1D6A8">'
        f'<h3>{name}</h3>'
        f'<h1 class="status-title" style="font-size: 30px;"><b>{status}</b></h1>'
        '</div>'
        f'<div class="bridge-lift-container">{lift_html}</div>'
        '</div>'
    )


# ── saved fixtures: legacy table pages ────────────────────────────────────────


def test_st_catharines_fixture_bridges_and_closure():
    sources = submodule("sources")
    page = sources.parse_page(group_html("st-catharines-thorold"), "st-catharines-thorold")
    assert page["page_title"] == "Bridge Status - St. Catharines / Thorold"
    names = [bridge["name"] for bridge in page["bridges"]]
    assert names == [
        "Lakeshore Rd (Bridge 1)",
        "Carlton St. (Bridge 3A)",
        "Queenston St. (Bridge 4)",
        "Glendale Ave. (Bridge 5)",
        "Highway 20 (Bridge 11)",
    ]
    for bridge in page["bridges"]:
        assert bridge["group"] == "st-catharines-thorold"
        assert bridge["group_label"] == "St. Catharines / Thorold"
        assert bridge["status"] == "Available"
        assert bridge["state"] == "available"
        assert bridge["available"] is True
        assert bridge["raising_soon"] is False
        assert bridge["raised_since"] is None
        assert bridge["signal"] == "green"
        assert bridge["next_arrival"] is None
        assert bridge["lift_forecast"] is None
    assert page["bridges"][0]["id"] == "st-catharines-thorold:lakeshore-rd-bridge-1"

    assert page["closures"] == [{
        "id": "16903",
        "closure_id": "16903",
        "group": "st-catharines-thorold",
        "group_label": "St. Catharines / Thorold",
        "bridge": "Queenston St. (Bridge 4)",
        "text": "Queenston St. (Bridge 4) Closure. JAN 6, 2027 - JAN 6, 2027, 09:00 - 16:00.",
        "url": "https://seaway-greatlakes.com/bridgestatus/detailsclosure/16903",
    }]


def test_port_colborne_fixture_reports_raised_bridge_and_dashes():
    sources = submodule("sources")
    page = sources.parse_page(group_html("port-colborne"), "port-colborne")
    assert page["page_title"] == "Bridge Status - Colborne"
    assert [bridge["name"] for bridge in page["bridges"]] == [
        "Main St. (Bridge 19)",
        "Mellanby Ave. (Bridge 19A)",
        "Clarence St. (Bridge 21)",
    ]
    assert [bridge["state"] for bridge in page["bridges"]] == [
        "available", "available", "unavailable",
    ]
    clarence = page["bridges"][2]
    assert clarence["status"] == "Unavailable (raised since 17:40)"
    assert clarence["raised_since"] == "17:40"
    assert clarence["available"] is False
    assert clarence["signal"] == "red"
    # "Next Arrival: ----" is not a time.
    assert all(bridge["next_arrival"] is None for bridge in page["bridges"])
    assert page["closures"] == []


def test_montreal_fixture_raising_soon_next_arrival_and_unicode_name():
    sources = submodule("sources")
    page = sources.parse_page(group_html("montreal-south-shore"), "montreal-south-shore")
    assert len(page["bridges"]) == 3
    downstream, upstream, recreo = page["bridges"]
    assert downstream["name"] == "Victoria Bridge Downstream"
    assert downstream["status"] == "Available (raising soon)"
    assert downstream["state"] == "raising_soon"
    assert downstream["available"] is True
    assert downstream["raising_soon"] is True
    assert downstream["signal"] == "yellow"
    assert downstream["next_arrival"] == "17:48"
    assert upstream["next_arrival"] == "17:48"
    assert recreo["name"] == "Sainte-Catherine/RécréoParc Bridge"
    assert recreo["status"] == "Available"
    assert recreo["state"] == "available"
    assert recreo["next_arrival"] is None
    assert recreo["id"] == "montreal-south-shore:sainte-catherine-recreoparc-bridge"


def test_kahnawake_fixture_unavailable_with_next_arrival():
    sources = submodule("sources")
    page = sources.parse_page(group_html("kahnawake"), "kahnawake")
    assert [bridge["name"] for bridge in page["bridges"]] == [
        "CP Railway Bridge 7A", "CP Railway Bridge 7B",
    ]
    for bridge in page["bridges"]:
        assert bridge["status"] == "Unavailable (raised since 16:31)"
        assert bridge["state"] == "unavailable"
        assert bridge["raised_since"] == "16:31"
        assert bridge["next_arrival"] == "17:53"
        assert bridge["signal"] == "red"
    assert page["closures"] == []


# ── saved fixture: card layout ────────────────────────────────────────────────


def test_salaberry_card_fixture():
    sources = submodule("sources")
    page = sources.parse_page(group_html("salaberry-beauharnois-suroit"), "salaberry-beauharnois-suroit")
    assert page["page_title"] == "Bridge Status - Salaberry / Beauharnois / Suroît Region"
    assert [bridge["name"] for bridge in page["bridges"]] == [
        "St-Louis-de-Gonzague Bridge",
        "Larocque Bridge (Salaberry-de-Valleyfield)",
    ]
    for bridge in page["bridges"]:
        assert bridge["status"] == "Available"
        assert bridge["state"] == "available"
        assert bridge["signal"] is None
        assert bridge["next_arrival"] is None
        assert bridge["lift_forecast"] == "No anticipated bridge lifts"
        assert bridge["group"] == "salaberry-beauharnois-suroit"
        assert bridge["group_label"] == "Salaberry / Beauharnois / Suroît"
    assert page["closures"] == []


def test_ids_are_unique_across_all_saved_fixtures():
    sources = submodule("sources")
    ids: list[str] = []
    for group_id in ("st-catharines-thorold", "port-colborne",
                     "salaberry-beauharnois-suroit", "montreal-south-shore", "kahnawake"):
        page = sources.parse_page(group_html(group_id), group_id)
        ids.extend(bridge["id"] for bridge in page["bridges"])
    assert len(ids) == 15
    assert len(set(ids)) == 15
    assert all(":" in bridge_id for bridge_id in ids)


# ── status normalisation ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("raw", "signal", "state", "available", "raising_soon", "raised_since"),
    [
        ("Available", "green", "available", True, False, None),
        ("Available (raising soon)", "yellow", "raising_soon", True, True, None),
        ("Unavailable (raised since 17:40)", "red", "unavailable", False, False, "17:40"),
        ("Unavailable", "red", "unavailable", False, False, None),
        ("Closed to traffic", None, "unavailable", False, False, None),
        ("Bridge closed", None, "unavailable", False, False, None),
        ("  available  ", None, "available", True, False, None),
        ("Standby", None, "unknown", False, False, None),
        (None, "green", "available", True, False, None),
        (None, "yellow", "raising_soon", True, True, None),
        (None, "red", "unavailable", False, False, None),
        (None, None, "unknown", False, False, None),
    ],
)
def test_normalize_status_table(raw, signal, state, available, raising_soon, raised_since):
    sources = submodule("sources")
    result = sources.normalize_status(raw, signal)
    assert result == {
        "state": state,
        "available": available,
        "raising_soon": raising_soon,
        "raised_since": raised_since,
    }


def test_signal_is_used_when_status_text_is_unclear():
    sources = submodule("sources")
    html = legacy_table("Odd Bridge", signal="red", status="Standby")
    bridge = sources.parse_page(html, "port-colborne")["bridges"][0]
    assert bridge["status"] == "Standby"
    assert bridge["state"] == "unavailable"  # red signal fallback
    assert bridge["available"] is False


def test_missing_status_and_missing_signal_is_unknown_not_available():
    sources = submodule("sources")
    html = (
        '<table id="grey_box"><tr><td></td><td><p>'
        '<span class="lgtextblack">Mystery Bridge</span></p></td></tr></table>'
    )
    bridge = sources.parse_page(html, "kahnawake")["bridges"][0]
    assert bridge["status"] is None
    assert bridge["signal"] is None
    assert bridge["state"] == "unknown"
    assert bridge["available"] is False
    assert bridge["raising_soon"] is False


# ── card layout edge cases ────────────────────────────────────────────────────


def test_card_layout_unavailable_and_multiple_lift_items():
    sources = submodule("sources")
    html = card_item(
        "Larocque Bridge",
        "Unavailable (raised since 09:05)",
        ["Next bridge lift at 10:15", "Next bridge lift at 11:00", "Next bridge lift at 10:15"],
    )
    page = sources.parse_page(html, "salaberry-beauharnois-suroit")
    bridge = page["bridges"][0]
    assert bridge["status"] == "Unavailable (raised since 09:05)"
    assert bridge["state"] == "unavailable"
    assert bridge["raised_since"] == "09:05"
    assert bridge["available"] is False
    assert bridge["lift_forecast"] == "Next bridge lift at 10:15; Next bridge lift at 11:00"


def test_card_layout_raising_soon():
    sources = submodule("sources")
    html = card_item("St-Louis Bridge", "Available (raising soon)", ["Lift expected 17:30"])
    bridge = sources.parse_page(html, "salaberry-beauharnois-suroit")["bridges"][0]
    assert bridge["state"] == "raising_soon"
    assert bridge["available"] is True
    assert bridge["raising_soon"] is True
    assert bridge["lift_forecast"] == "Lift expected 17:30"


def test_visible_text_outside_card_items_is_not_treated_as_a_bridge():
    sources = submodule("sources")
    html = (
        '<h3>Not a bridge name</h3><p class="item-data">Stray forecast</p>'
        + card_item("Real Bridge", "Available")
    )
    page = sources.parse_page(html, "salaberry-beauharnois-suroit")
    assert [bridge["name"] for bridge in page["bridges"]] == ["Real Bridge"]
    assert page["bridges"][0]["lift_forecast"] is None


# ── next arrival parsing ──────────────────────────────────────────────────────


def test_legacy_next_arrival_variants():
    sources = submodule("sources")
    assert sources.parse_next_arrival("Next Arrival: 17:48") == "17:48"
    assert sources.parse_next_arrival("Next Arrival: 9:05") == "9:05"
    assert sources.parse_next_arrival("Next Arrival: ----") is None
    assert sources.parse_next_arrival("No arrivals") is None


def test_legacy_next_arrival_is_attached_to_the_bridge():
    sources = submodule("sources")
    html = legacy_table(
        "Glendale Ave. (Bridge 5)", status="Available",
        extra='<p><span class="lgtextblack10">Next Arrival: 17:48</span></p>',
    )
    bridge = sources.parse_page(html, "st-catharines-thorold")["bridges"][0]
    assert bridge["next_arrival"] == "17:48"


# ── closure notices ───────────────────────────────────────────────────────────


def test_unlinked_closure_block_is_still_captured():
    sources = submodule("sources")
    html = legacy_table("Lakeshore Rd (Bridge 1)", status="Available") + (
        '<table width="100%" id="rcorners4"><tbody><tr><td>'
        '<p class="title">PLANNED BRIDGE CLOSURE NOTIFICATIONS</p>'
        '<div class="closuretext">•&nbsp; Queenston St. (Bridge 4) Closure. '
        'JAN 6, 2027 - JAN 6, 2027, 09:00 - 16:00.</div>'
        '</td></tr></tbody></table>'
    )
    closures = sources.parse_page(html, "st-catharines-thorold")["closures"]
    assert closures == [{
        "id": None,
        "closure_id": None,
        "group": "st-catharines-thorold",
        "group_label": "St. Catharines / Thorold",
        "bridge": "Queenston St. (Bridge 4)",
        "text": "Queenston St. (Bridge 4) Closure. JAN 6, 2027 - JAN 6, 2027, 09:00 - 16:00.",
        "url": None,
    }]


def test_multiple_closure_links_are_each_captured():
    sources = submodule("sources")
    html = legacy_table("Lakeshore Rd (Bridge 1)", status="Available") + (
        '<div class="closuretext">• <a href="/bridgestatus/detailsclosure/101">Alpha Rd Closure. JAN 2, 2027.</a></div>'
        '<div class="closuretext">• <a href="/bridgestatus/detailsclosure/102">Beta Rd Closure. JAN 3, 2027.</a></div>'
    )
    closures = sources.parse_page(html, "st-catharines-thorold")["closures"]
    assert [c["closure_id"] for c in closures] == ["101", "102"]
    assert [c["bridge"] for c in closures] == ["Alpha Rd", "Beta Rd"]
    assert closures[1]["url"] == "https://seaway-greatlakes.com/bridgestatus/detailsclosure/102"


def test_closure_link_on_another_host_drops_the_url_but_keeps_the_notice():
    sources = submodule("sources")
    html = legacy_table("Lakeshore Rd (Bridge 1)", status="Available") + (
        '<div class="closuretext">• '
        '<a href="https://evil.example/bridgestatus/detailsclosure/77">Road X Closure. JAN 2, 2027.</a>'
        '</div>'
    )
    closure = sources.parse_page(html, "st-catharines-thorold")["closures"][0]
    assert closure["text"] == "Road X Closure. JAN 2, 2027."
    assert closure["bridge"] == "Road X"
    assert closure["closure_id"] is None
    assert closure["url"] is None


def test_closure_without_a_closure_word_has_no_bridge_name():
    sources = submodule("sources")
    html = legacy_table("Lakeshore Rd (Bridge 1)", status="Available") + (
        '<div class="closuretext">• <a href="/bridgestatus/detailsclosure/5">'
        'Bridge out until further notice</a></div>'
    )
    closure = sources.parse_page(html, "st-catharines-thorold")["closures"][0]
    assert closure["bridge"] is None
    assert closure["closure_id"] == "5"


# ── identity and failure behaviour ────────────────────────────────────────────


def test_duplicate_bridge_names_keep_counter_suffix_ids():
    sources = submodule("sources")
    html = legacy_table("Main St. (Bridge 19)", status="Available") * 2
    bridges = sources.parse_page(html, "port-colborne")["bridges"]
    assert [b["id"] for b in bridges] == [
        "port-colborne:main-st-bridge-19",
        "port-colborne:main-st-bridge-19-2",
    ]


def test_empty_or_unrecognised_markup_raises_source_error():
    sources = submodule("sources")
    for html in ("", "<html><body><p>Nothing here</p></body></html>", b"<html></html>"):
        with pytest.raises(Exception) as info:
            sources.parse_page(html, "port-colborne")
        assert isinstance(info.value, sources.SourceError)
        assert "markup may have changed" in str(info.value)
        assert "Port Colborne" in str(info.value)


def test_bytes_input_is_decoded():
    sources = submodule("sources")
    page = sources.parse_page(
        legacy_table("Glendale Ave. (Bridge 5)", status="Available").encode("utf-8"),
        sources.GROUPS["st-catharines-thorold"],
    )
    assert page["bridges"][0]["group_label"] == "St. Catharines / Thorold"


# ── group resolution ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "all"),
        ("", "all"),
        ("all", "all"),
        ("st-catharines-thorold", "st-catharines-thorold"),
        ("St. Catharines / Thorold", "st-catharines-thorold"),
        ("st catharines", "st-catharines-thorold"),
        ("Thorold", "st-catharines-thorold"),
        ("sct", "st-catharines-thorold"),
        ("BridgeSCT", "st-catharines-thorold"),
        ("Port Colborne", "port-colborne"),
        ("Colborne", "port-colborne"),
        ("pc", "port-colborne"),
        ("BridgePC", "port-colborne"),
        ("Salaberry / Beauharnois / Suroît", "salaberry-beauharnois-suroit"),
        ("suroit", "salaberry-beauharnois-suroit"),
        ("SBS", "salaberry-beauharnois-suroit"),
        ("BridgeSBS", "salaberry-beauharnois-suroit"),
        ("Montreal South Shore", "montreal-south-shore"),
        ("south-shore", "montreal-south-shore"),
        ("m", "montreal-south-shore"),
        ("BridgeM", "montreal-south-shore"),
        ("Kahnawake", "kahnawake"),
        ("k", "kahnawake"),
        ("BridgeK", "kahnawake"),
    ],
)
def test_resolve_group_accepts_ids_labels_keys_and_aliases(value, expected):
    sources = submodule("sources")
    assert sources.resolve_group(value) == expected


def test_resolve_group_rejects_unknown_values():
    sources = submodule("sources")
    with pytest.raises(ValueError) as info:
        sources.resolve_group("Atlantis")
    message = str(info.value)
    assert "Unknown bridge group" in message
    assert "st-catharines-thorold" in message
    assert "kahnawake" in message
