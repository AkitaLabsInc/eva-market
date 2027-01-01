"""Pure codec tests: line parsing, IRC formatting, CTCP, splitting, mentions, targets."""

from __future__ import annotations

import pytest

from eva_irc_plugin import irc_codec as codec


class TestParseLine:
    def test_prefix_params_and_trailing(self):
        line = codec.parse_line(":nick!user@host PRIVMSG #chan :hello world")
        assert line is not None
        assert line.prefix == "nick!user@host"
        assert line.command == "PRIVMSG"
        assert line.params == ("#chan", "hello world")
        assert line.nick == "nick"
        assert line.user == "user"
        assert line.host == "host"
        assert line.target == "#chan"
        assert line.text == "hello world"

    def test_no_prefix_and_no_trailing(self):
        line = codec.parse_line("PING :token")
        assert line.prefix == ""
        assert line.command == "PING"
        assert line.params == ("token",)
        line = codec.parse_line("JOIN #chan")
        assert line.params == ("#chan",)

    def test_empty_trailing_and_colons_inside_trailing(self):
        line = codec.parse_line(":a!b@c PRIVMSG #x :")
        assert line.params == ("#x", "")
        line = codec.parse_line(":a!b@c PRIVMSG #x :time: 12:30")
        assert line.text == "time: 12:30"

    def test_multiple_middle_params(self):
        line = codec.parse_line(":irc.example 353 eva = #chan :@eva alice +bob")
        assert line.command == "353"
        assert line.params == ("eva", "=", "#chan", "@eva alice +bob")

    def test_message_tags_are_ignored(self):
        line = codec.parse_line(
            "@time=2027-01-01T00:00:00Z;account=alice :alice!a@h PRIVMSG #x :hi"
        )
        assert line.command == "PRIVMSG"
        assert line.nick == "alice"
        assert line.text == "hi"

    def test_command_is_uppercased(self):
        assert codec.parse_line("privmsg #x :hi").command == "PRIVMSG"
        assert codec.parse_line(":srv 001 eva :Welcome").command == "001"

    def test_malformed_lines_return_none(self):
        assert codec.parse_line("") is None
        assert codec.parse_line("   ") is None
        assert codec.parse_line(":onlyprefix") is None
        assert codec.parse_line("@tags") is None
        assert codec.parse_line(":prefix ") is None

    def test_server_prefix_has_no_nick(self):
        line = codec.parse_line(":irc.example.org 001 eva :Welcome")
        assert line.nick == ""
        assert line.user == ""
        assert line.host == ""
        assert line.params == ("eva", "Welcome")

    def test_crlf_is_stripped(self):
        line = codec.parse_line(":a!b@c PRIVMSG #x :hi\r\n")
        assert line.text == "hi"


class TestCasefoldAndNames:
    def test_rfc1459_casemapping(self):
        assert codec.irc_casefold("EVA[Bot]") == "eva{bot}"
        assert codec.irc_casefold("a\\b^c") == "a|b~c"
        assert codec.irc_casefold("Eva|Bot") == codec.irc_casefold("eva|bot")

    @pytest.mark.parametrize("name", ["#general", "&local", "+modeless", "!safe", "#a-b_c"])
    def test_channels(self, name):
        assert codec.is_channel(name)

    @pytest.mark.parametrize("name", ["", "#", "general", "#with space", "#a,b", "eva", "x" * 60])
    def test_not_channels(self, name):
        assert not codec.is_channel(name)

    @pytest.mark.parametrize("nick", ["eva", "Eva_", "eva-bot", "[bot]", "a", "eva|1"])
    def test_valid_nicks(self, nick):
        assert codec.is_valid_nick(nick)

    @pytest.mark.parametrize("nick", ["", "9eva", "eva bot", "eva!", "a" * 31, "eva\r\n"])
    def test_invalid_nicks(self, nick):
        assert not codec.is_valid_nick(nick)

    def test_valid_target(self):
        assert codec.valid_target("#general")
        assert codec.valid_target("alice")
        assert not codec.valid_target("")
        assert not codec.valid_target("#bad target")
        assert not codec.valid_target("#a,b")
        assert not codec.valid_target("bad:target")

    def test_alternate_nick_grows_with_attempts(self):
        assert codec.alternate_nick("eva", 1) == "eva_"
        assert codec.alternate_nick("eva", 2) == "eva__"
        assert codec.alternate_nick("eva", 3) == "eva___"
        assert codec.alternate_nick("eva", 4) == "eva_4"
        assert len(codec.alternate_nick("x" * 40, 1)) <= codec.MAX_NICK_LENGTH


class TestFormatting:
    def test_strips_bold_italic_underline_and_reset(self):
        raw = "\x02bold\x02 \x1ditalic\x1d \x1funder\x1f \x1estrike\x1e \x0fplain"
        assert codec.strip_formatting(raw) == "bold italic under strike plain"

    def test_strips_mirc_and_hex_colours_with_arguments(self):
        raw = "\x0304red\x03 \x0304,05red on white\x03 \x0388,12x\x03 \x04ff00aared\x04 ok"
        assert codec.strip_formatting(raw) == "red red on white x red ok"

    def test_bare_colour_code_does_not_eat_plain_digits(self):
        assert codec.strip_formatting("a\x03" + "b") == "ab"
        assert codec.strip_formatting("\x0301one\x03two") == "onetwo"

    def test_strips_other_controls_and_keeps_text(self):
        assert codec.strip_formatting("he\x07llo\x00 \x11mono\x11") == "hello mono"

    def test_sanitize_outbound_removes_format_codes_but_keeps_newlines(self):
        raw = "line1\r\nline2\rline3\x02bold\x02\x03"
        assert codec.sanitize_outbound(raw) == "line1\nline2\nline3bold"


class TestCtcp:
    def test_action(self):
        assert codec.parse_ctcp("\x01ACTION waves hello\x01") == ("ACTION", "waves hello")

    def test_action_with_spaces(self):
        verb, body = codec.parse_ctcp("\x01ACTION  spaced  \x01")
        assert verb == "ACTION" and body.strip() == "spaced"

    def test_other_verbs(self):
        assert codec.parse_ctcp("\x01VERSION\x01") == ("VERSION", "")
        assert codec.parse_ctcp("\x01PING 12345\x01") == ("PING", "12345")

    def test_plain_text(self):
        assert codec.parse_ctcp("hello") == ("", "hello")
        assert codec.parse_ctcp("mix \x01ACTION x\x01 text") == ("", "mix \x01ACTION x\x01 text")


class TestBudgetAndSplitting:
    def test_line_budget_keeps_full_relayed_line_under_512(self):
        budget = codec.line_text_budget("eva", "eva", "#general")
        host = "h" * codec.MAX_HOSTNAME_BYTES
        relayed = f":eva!eva@{host} PRIVMSG #general :" + ("a" * budget)
        assert len(relayed.encode()) + 2 == codec.IRC_LINE_LIMIT

    def test_short_message_is_one_chunk(self):
        assert codec.split_message("hello world", 400) == ["hello world"]

    def test_empty_and_blank_lines_are_dropped(self):
        assert codec.split_message("", 400) == []
        assert codec.split_message("  \n\n\t\n", 400) == []

    def test_newlines_split_messages(self):
        assert codec.split_message("one\ntwo\n\nthree", 400) == ["one", "two", "three"]

    def test_every_chunk_within_byte_budget_for_ascii(self):
        text = "word " * 300
        chunks = codec.split_message(text, 100)
        assert len(chunks) > 1
        assert all(len(chunk.encode("utf-8")) <= 100 for chunk in chunks)
        assert " ".join(chunks) == " ".join(text.split())

    def test_hard_cut_long_word(self):
        chunks = codec.split_message("a" * 10, 4)
        assert chunks == ["aaaa", "aaaa", "aa"]

    def test_prefers_word_boundaries(self):
        assert codec.split_message("hello world", 7) == ["hello", "world"]

    def test_multibyte_chars_are_never_split(self):
        text = "é" * 10  # 2 bytes each
        chunks = codec.split_message(text, 5)
        assert all(len(chunk.encode("utf-8")) <= 5 for chunk in chunks)
        assert "".join(chunks) == text

    def test_multibyte_word_wrap(self):
        text = "héllo wörld ça va"
        chunks = codec.split_message(text, 12)
        assert all(len(chunk.encode("utf-8")) <= 12 for chunk in chunks)
        assert " ".join(chunks).split() == text.split()

    def test_action_budget_subtracts_ctcp_wrapper(self):
        budget = codec.line_text_budget("eva", "eva", "#test")
        body_budget = codec.action_text_budget(budget)
        assert body_budget == budget - len("\x01ACTION \x01")


class TestMentions:
    def test_leading_address_forms_are_stripped(self):
        assert codec.strip_mention("eva: hello", ("eva",)) == (True, "hello")
        assert codec.strip_mention("eva, hello", ("eva",)) == (True, "hello")
        assert codec.strip_mention("eva hello", ("eva",)) == (True, "hello")
        assert codec.strip_mention("@eva: hello", ("eva",)) == (True, "hello")
        assert codec.strip_mention("  Eva: hello", ("eva",)) == (True, "hello")

    def test_mention_in_the_middle_keeps_text(self):
        assert codec.strip_mention("hey eva, look", ("eva",)) == (True, "hey eva, look")

    def test_word_boundaries(self):
        assert codec.strip_mention("evacuate the building", ("eva",)) == (
            False,
            "evacuate the building",
        )
        assert codec.strip_mention("evabot: hi", ("eva",))[0] is False

    def test_no_mention(self):
        assert codec.strip_mention("hello everyone", ("eva",)) == (False, "hello everyone")

    def test_only_address_leaves_empty_text(self):
        assert codec.strip_mention("eva:", ("eva",)) == (True, "")

    def test_candidates_tried_in_order_and_special_nicks(self):
        assert codec.strip_mention("eva_: hi", ("eva", "eva_")) == (True, "hi")
        assert codec.strip_mention("bot|1: hi", ("bot|1",)) == (True, "hi")
        assert codec.strip_mention("bot[1]: hi", ("bot[1]",)) == (True, "hi")

    def test_empty_nick_never_matches(self):
        assert codec.strip_mention("anything", ("",)) == (False, "anything")


class TestDuration:
    def test_format_duration(self):
        assert codec.format_duration(0) == "0s"
        assert codec.format_duration(42.9) == "42s"
        assert codec.format_duration(192) == "3m12s"
        assert codec.format_duration(7500) == "2h05m"
