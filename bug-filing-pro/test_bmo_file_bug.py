import contextlib
import importlib.machinery
import importlib.util
import io
from pathlib import Path
import tempfile
import unittest
from unittest import mock
import urllib.parse


def load_module():
    loader = importlib.machinery.SourceFileLoader(
        "bmo_file_bug", str(Path(__file__).with_name("bmo-file-bug"))
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


bmo_file_bug = load_module()


class ResolveGroupNamesTest(unittest.TestCase):
    def test_preserves_internal_names_without_api_lookup(self):
        def unexpected_api(*args, **kwargs):
            self.fail("internal names must not trigger an API lookup")

        self.assertEqual(
            bmo_file_bug.resolve_group_names(
                ["media-core-security"], group_api=unexpected_api
            ),
            ["media-core-security"],
        )

    def test_resolves_visible_label(self):
        calls = []

        def group_api(*args, **kwargs):
            calls.append((args, kwargs))
            return {
                "groups": [
                    {
                        "name": "media-core-security",
                        "description": "Security-Sensitive Media Bug",
                    }
                ]
            }

        self.assertEqual(
            bmo_file_bug.resolve_group_names(
                ["Security-Sensitive Media Bug"], group_api=group_api
            ),
            ["media-core-security"],
        )
        self.assertEqual(calls, [(("GET", "group"), {"on_error": "raise"})])

    def test_resolves_visible_label_case_insensitively(self):
        def group_api(*args, **kwargs):
            return {
                "groups": [
                    {
                        "name": "media-core-security",
                        "description": "Security-Sensitive Media Bug",
                    }
                ]
            }

        self.assertEqual(
            bmo_file_bug.resolve_group_names(
                ["security-sensitive media bug"], group_api=group_api
            ),
            ["media-core-security"],
        )

    def test_rejects_unknown_visible_label(self):
        def group_api(*args, **kwargs):
            return {"groups": []}

        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), self.assertRaises(
            SystemExit
        ) as raised:
            bmo_file_bug.resolve_group_names(
                ["Missing Security Group"], group_api=group_api
            )
        self.assertEqual(raised.exception.code, 2)
        self.assertIn(
            "unknown or unavailable Bugzilla group label", stderr.getvalue()
        )

    def test_browser_form_reports_omitted_groups(self):
        skipped = bmo_file_bug._skipped_for_form(
            {"groups": ["Security-Sensitive Media Bug"]}, []
        )
        self.assertEqual(skipped, ["groups: Security-Sensitive Media Bug"])


class WhiteboardTest(unittest.TestCase):
    def test_create_payload_includes_whiteboard(self):
        args = bmo_file_bug.build_parser().parse_args([
            "create",
            "--product", "Core",
            "--component", "Audio/Video",
            "--summary", "Test bug",
            "--description", "Test description",
            "--whiteboard", "[Keep hidden]",
        ])

        payload = bmo_file_bug.build_bug_payload(args)

        self.assertEqual(payload["whiteboard"], "[Keep hidden]")

    def test_flags_dry_run_includes_whiteboard(self):
        args = bmo_file_bug.build_parser().parse_args([
            "flags", "123",
            "--whiteboard", "[Keep hidden]",
            "--dry-run",
            "--preview", "none",
        ])
        stdout = io.StringIO()

        with contextlib.redirect_stdout(stdout):
            args.func(args)

        self.assertIn('"whiteboard": "[Keep hidden]"', stdout.getvalue())

    def test_browser_form_includes_whiteboard(self):
        url = bmo_file_bug._enter_bug_url({
            "product": "Core",
            "component": "Audio/Video",
            "summary": "Test bug",
            "whiteboard": "[Keep hidden]",
        })

        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)

        self.assertEqual(query["status_whiteboard"], ["[Keep hidden]"])

    def test_rejects_duplicate_whiteboard_settings(self):
        args = bmo_file_bug.build_parser().parse_args([
            "create",
            "--product", "Core",
            "--component", "Audio/Video",
            "--summary", "Test bug",
            "--description", "Test description",
            "--whiteboard", "one",
            "--field", "whiteboard=two",
        ])

        with contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as raised:
                bmo_file_bug.build_bug_payload(args)

        self.assertEqual(raised.exception.code, 2)


class FlagsCommentAndClearTest(unittest.TestCase):
    def run_flags(self, argv, flag_api=None):
        args = bmo_file_bug.build_parser().parse_args([
            "flags",
            "123",
            *argv,
            "--dry-run",
            "--preview",
            "none",
        ])
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            bmo_file_bug.cmd_flags(args, flag_api=flag_api)
        return stdout.getvalue()

    def test_comment_file_is_posted_as_markdown(self):
        with tempfile.NamedTemporaryFile("w", suffix=".md") as fh:
            fh.write("Not *affected*.\n")
            fh.flush()
            out = self.run_flags(["--comment-file", fh.name])
        self.assertIn('"body": "Not *affected*.\\n"', out)
        self.assertIn('"is_markdown": true', out)

    def test_rejects_empty_comment_file(self):
        with tempfile.NamedTemporaryFile("w", suffix=".md") as fh:
            with contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    self.run_flags(["--comment-file", fh.name])
        self.assertEqual(raised.exception.code, 2)

    def flag_api(self, flags):
        calls = []

        def api(*args, **kwargs):
            calls.append((args, kwargs))
            return {"bugs": [{"flags": flags}]}

        return api, calls

    def test_clear_resolves_flag_id(self):
        api, calls = self.flag_api([
            {"id": 7, "name": "needinfo", "requestee": "a@example.com"},
            {"id": 8, "name": "sec-approval"},
        ])
        out = self.run_flags(["--flag", "needinfo:X"], flag_api=api)
        self.assertIn('"id": 7', out)
        self.assertNotIn('"name": "needinfo"', out)
        self.assertEqual(
            calls, [(("GET", "bug/123?include_fields=flags"), {"on_error": "raise"})]
        )

    def test_clear_matches_requestee(self):
        api, _ = self.flag_api([
            {"id": 7, "name": "needinfo", "requestee": "a@example.com"},
            {"id": 9, "name": "needinfo", "requestee": "b@example.com"},
        ])
        out = self.run_flags(["--flag", "needinfo:X:b@example.com"], flag_api=api)
        self.assertIn('"id": 9', out)
        self.assertNotIn('"id": 7', out)

    def test_clear_rejects_ambiguous_or_missing_flag(self):
        api, _ = self.flag_api([
            {"id": 7, "name": "needinfo", "requestee": "a@example.com"},
            {"id": 9, "name": "needinfo", "requestee": "b@example.com"},
        ])
        for spec in ("needinfo:X", "needinfo:X:c@example.com"):
            with self.subTest(spec=spec):
                with contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit) as raised:
                        self.run_flags(["--flag", spec], flag_api=api)
                self.assertEqual(raised.exception.code, 2)

    def test_setting_flags_needs_no_lookup(self):
        def unexpected_api(*args, **kwargs):
            self.fail("only cleared flags need an id lookup")

        out = self.run_flags(
            ["--flag", "needinfo:?:a@example.com"], flag_api=unexpected_api
        )
        self.assertIn('"name": "needinfo"', out)


def preview_html(run):
    """Return the page that run() opens for --preview html."""
    pages = []

    def capture(path, is_file=False):
        pages.append(Path(path).read_text(encoding="utf-8"))
        Path(path).unlink()

    with mock.patch.object(bmo_file_bug, "_open", capture):
        with contextlib.redirect_stdout(io.StringIO()):
            run()
    return pages[0]


class AttachmentChangeTest(unittest.TestCase):
    def run_flags(self, *argv, flag_api=None):
        args = bmo_file_bug.build_parser().parse_args(
            ["flags", "123", *argv, "--dry-run", "--preview", "none"])
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            bmo_file_bug.cmd_flags(args, flag_api=flag_api)
        return stdout.getvalue()

    def test_clear_looks_up_the_attachment_flag(self):
        calls = []

        def api(method, path, on_error):
            calls.append((method, path))
            return {"bugs": {}, "attachments": {"5": {"flags": [
                {"id": 7, "name": "review", "requestee": "a@example.com"},
                {"id": 8, "name": "review", "requestee": "b@example.com"},
            ]}}}

        out = self.run_flags(
            "--attachment", "5", "--attachment-flag", "review:X:b@example.com",
            flag_api=api)
        self.assertEqual(calls, [("GET", "bug/attachment/5?include_fields=flags")])
        self.assertIn('"id": 8', out)
        self.assertNotIn('"name": "review"', out)

        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as raised:
                self.run_flags("--attachment", "5", "--attachment-flag",
                               "review:X", flag_api=api)
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("attachment 5 has 2 review flags", stderr.getvalue())

    def test_failed_lookup_is_reported(self):
        def api(*args, **kwargs):
            raise bmo_file_bug.BMOError(404, "no such attachment")

        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as raised:
                self.run_flags("--attachment", "5", "--attachment-flag",
                               "review:X", flag_api=api)
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("no such attachment", stderr.getvalue())

    def test_obsolete_and_comment_are_sent_with_the_attachment(self):
        out = self.run_flags("--attachment", "5", "--obsolete",
                             "--attachment-comment", "Superseded.")
        self.assertIn("PUT /rest/bug/attachment/5", out)
        self.assertIn('"is_obsolete": true', out)
        self.assertIn('"comment": "Superseded."', out)
        self.assertNotIn("PUT /rest/bug/123", out)

    def test_attachment_options_require_an_attachment(self):
        for argv in (["--obsolete"], ["--attachment-comment", "x"]):
            with self.subTest(argv=argv):
                with contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit) as raised:
                        self.run_flags(*argv)
                self.assertEqual(raised.exception.code, 2)

    def test_preview_shows_every_change(self):
        args = bmo_file_bug.build_parser().parse_args([
            "flags", "123", "--flag", "needinfo:X",
            "--attachment", "5", "--obsolete",
            "--attachment-comment", "Superseded.",
            "--dry-run", "--preview", "html",
        ])
        flags = {"bugs": [{"flags": [{"id": 7, "name": "needinfo"}]}]}
        page = preview_html(lambda: bmo_file_bug.cmd_flags(
            args, flag_api=lambda *a, **k: flags))
        self.assertIn("<code>needinfoX</code>", page)
        self.assertIn("Mark attachment obsolete", page)
        self.assertIn("Superseded.", page)


class BrowserFormTest(unittest.TestCase):
    def test_lists_are_sent_as_one_value(self):
        # enter_bug.cgi keeps only the first of a repeated parameter.
        args = bmo_file_bug.build_parser().parse_args([
            "create", "--product", "Core", "--component", "Audio/Video",
            "--summary", "Test bug", "--description", "Text",
            "--blocks", "1", "--blocks", "2", "--depends-on", "3,4",
            "--see-also", "https://example.com/a",
            "--see-also", "https://example.com/b",
        ])
        url = bmo_file_bug._enter_bug_url(bmo_file_bug.build_bug_payload(args))
        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        self.assertEqual(query["blocked"], ["1,2"])
        self.assertEqual(query["dependson"], ["3,4"])
        self.assertEqual(
            query["see_also"], ["https://example.com/a,https://example.com/b"])


    def test_nothing_is_dropped_silently(self):
        args = bmo_file_bug.build_parser().parse_args([
            "create", "--product", "Core", "--component", "Audio/Video",
            "--summary", "Test bug", "--description", "Text",
            "--type", "defect", "--severity", "S2", "--priority", "P2",
            "--op-sys", "Linux", "--platform", "x86_64", "--keywords", "crash",
            "--blocks", "1", "--depends-on", "2", "--regressed-by", "3",
            "--see-also", "https://example.com/a", "--assigned-to", "me@example.com",
            "--cc", "a@example.com,b@example.com", "--group", "some-group",
            "--whiteboard", "[note]", "--flag", "needinfo:?:c@example.com",
            "--field", "cf_status_firefox142=affected",
            "--field", "url=https://example.com/page",
        ])
        bug = bmo_file_bug.build_bug_payload(args)
        opened = []
        stdout = io.StringIO()
        with mock.patch.object(bmo_file_bug, "_open", opened.append):
            with contextlib.redirect_stdout(stdout):
                bmo_file_bug.file_via_browser(bug, [])
        query = urllib.parse.parse_qs(urllib.parse.urlparse(opened[0]).query)
        self.assertEqual(query["cc"], ["a@example.com,b@example.com"])
        self.assertEqual(query["cf_status_firefox142"], ["affected"])

        missing, maybe_ignored = stdout.getvalue().split("may ignore these")
        self.assertIn("flags: needinfo? -> c@example.com", missing)
        self.assertIn("groups: some-group", missing)
        self.assertIn("url: https://example.com/page", missing)
        self.assertIn("cf_status_firefox142: affected", maybe_ignored)

        # Every field is either in the form or in a warning.
        for name in bug:
            with self.subTest(field=name):
                param = bmo_file_bug.FORM_PARAMS.get(name, name)
                self.assertTrue(param in query or f"{name}: " in missing)

    def test_no_warning_when_the_form_carries_everything(self):
        stdout = io.StringIO()
        with mock.patch.object(bmo_file_bug, "_open", lambda url: None):
            with contextlib.redirect_stdout(stdout):
                bmo_file_bug.file_via_browser(
                    {"product": "Core", "component": "Audio/Video",
                     "summary": "Test bug", "cc": ["a@example.com"]}, [])
        self.assertNotIn("NOTE", stdout.getvalue())


class RegressedByTest(unittest.TestCase):
    def parse(self, *argv):
        return bmo_file_bug.build_parser().parse_args([
            "create", "--product", "Core", "--component", "Audio/Video",
            "--summary", "Test bug", "--description", "Text",
            "--regressed-by", "11,12", *argv,
        ])

    def test_payload_and_browser_form(self):
        bug = bmo_file_bug.build_bug_payload(self.parse())
        self.assertEqual(bug["regressed_by"], [11, 12])
        query = urllib.parse.urlparse(bmo_file_bug._enter_bug_url(bug)).query
        self.assertEqual(urllib.parse.parse_qs(query)["regressed_by"], ["11,12"])

    def test_preview_lists_it(self):
        args = self.parse("--dry-run", "--preview", "html")
        page = preview_html(lambda: bmo_file_bug.cmd_create(args))
        self.assertIn("<th>Regressed by</th><td>11, 12</td>", page)


if __name__ == "__main__":
    unittest.main()
