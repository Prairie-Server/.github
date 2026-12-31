"""Unit tests for the audit's compile-break checks. Run: python3 -m unittest test_prairie_sync"""
import json
import os
import tempfile
import unittest

import prairie_sync as ps


class FakeCat:
    def __init__(self, files):
        self.files = files

    def get(self, oid):
        return self.files[oid].encode()


def tree(files):
    return {p: ("100644", p) for p in files}, FakeCat(files)


never = lambda p: False


class DuplicateDecls(unittest.TestCase):
    def test_go_constant_declared_in_two_files_of_a_package(self):
        t, cat = tree({"pkg/a.go": "package pkg\n\nconst (\n\tDefaultInterval = 10\n)\n",
                       "pkg/b.go": "package pkg\n\nconst DefaultInterval = 10.0\n"})
        self.assertIn("pkg (pkg): DefaultInterval", ps.duplicate_decls(cat, t, ["pkg/a.go"], never))

    def test_go_platform_variants_are_not_duplicates(self):
        t, cat = tree({"pkg/x_linux.go": "package pkg\n\nfunc statFS() {}\n",
                       "pkg/x_other.go": "//go:build !linux\n\npackage pkg\n\nfunc statFS() {}\n"})
        self.assertEqual({}, ps.duplicate_decls(cat, t, ["pkg/x_linux.go"], never))

    def test_swift_stored_property_added_by_both_sides(self):
        src = "struct R {\n    let a: String?\n    var userCode: String? = nil\n    var userCode: String? = nil\n}\n"
        t, cat = tree({"R.swift": src})
        self.assertIn("R.swift: userCode", ps.duplicate_decls(cat, t, ["R.swift"], never))

    def test_swift_conditional_compilation_and_sibling_params(self):
        swift = ("struct V {\n#if os(tvOS)\n    @State var sel = 0\n#endif\n#if os(iOS)\n"
                 "    @State var sel = 1\n#endif\n}\n")
        kt = "sealed class R {\n    data class A(\n        val id: String,\n    ) : R()\n    data class B(\n        val id: String,\n    ) : R()\n}\n"
        t, cat = tree({"V.swift": swift, "R.kt": kt})
        self.assertEqual({}, ps.duplicate_decls(cat, t, ["V.swift", "R.kt"], never))

    def test_kotlin_extension_properties_and_swift_static_twins(self):
        kt = ("class Reg {\n    private val Item.removable: Boolean\n        get() = true\n"
              "    private val Item.unqueued: Boolean\n        get() = removable\n    val id: String = \"\"\n}\n")
        swift = "struct S {\n    static let key = \"k\"\n    let key: String\n}\n"
        t, cat = tree({"Reg.kt": kt, "S.swift": swift})
        self.assertEqual({}, ps.duplicate_decls(cat, t, ["Reg.kt", "S.swift"], never))
        t, cat = tree({"D.kt": "class D {\n    val id = 1\n    val id = 2\n}\n"})
        self.assertIn("D.kt: id", ps.duplicate_decls(cat, t, ["D.kt"], never))


class DanglingSymbols(unittest.TestCase):
    def test_type_removed_upstream_but_still_used(self):
        cat = FakeCat({"old": "struct AuroraEyebrow {}\n", "new": "struct Other {}\n", "use": "let x = AuroraEyebrow()\n"})
        ours = {"Style.swift": ("100644", "old"), "V.swift": ("100644", "use")}
        res = {"Style.swift": ("100644", "new"), "V.swift": ("100644", "use")}
        self.assertIn("AuroraEyebrow", ps.dangling_symbols(cat, ours, {}, res, never))

    def test_locals_fields_and_comments_are_not_reported(self):
        ours, cat = tree({"a.go": "package a\n\nfunc helper() {}\n"})
        res = {"b.go": ("100644", "b.go")}
        cat.files["b.go"] = ("package a\n\ntype hooks struct {\n\thelper func()\n}\n\n"
                             "// helper used to exist\nfunc f(h hooks) { h.helper() }\n")
        self.assertEqual({}, ps.dangling_symbols(cat, ours, {}, res, never))

    def test_go_field_and_param_name_lists_declare_every_name(self):
        ours, cat = tree({"a.go": "package a\n\nfunc matchCode() {}\nfunc userCode() {}\nfunc limit() {}\n"})
        res = {"b.go": ("100644", "b.go")}
        cat.files["b.go"] = ("package a\n\ntype req struct {\n\tdeviceCode, userCode, matchCode string // codes\n}\n\n"
                             "func f(offset, limit int) int { return offset + limit }\n"
                             "func g(r req) string { return r.userCode + r.matchCode }\n")
        self.assertEqual({}, ps.dangling_symbols(cat, ours, {}, res, never))


class ProtectTokens(unittest.TestCase):
    def test_prefix_token_ending_in_punctuation_protects_keys(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump({"content": [["silo", "prairie"]], "protect_tokens": ["silo.admin.advanced.", "siloserver"]}, f)
        try:
            rb = ps.Rebrander(f.name)
        finally:
            os.remove(f.name)
        self.assertEqual(b'k = "silo.admin.advanced.playback"; siloserver; prairie.x; prairieservers',
                         rb.text(b'k = "silo.admin.advanced.playback"; siloserver; silo.x; siloservers'))


class ServerRebrand(unittest.TestCase):
    """Strings the server kept as silo (or renamed differently) must survive the rebrand."""

    rb = ps.Rebrander(os.path.join(os.path.dirname(os.path.abspath(__file__)), "rules", "server.json"))

    def check(self, upstream, want):
        self.assertEqual(want, self.rb.text(upstream.encode()).decode())

    def test_kept_identifiers(self):
        self.check('"urn:silo:request:" + id', '"urn:silo:request:" + id')
        self.check('"SUBSCRIBE silo:admin@db3 silo:transcode-move@db3"', '"SUBSCRIBE silo:admin@db3 prairie:transcode-move@db3"')
        self.check('"-NOPERM User silo has no permissions"', '"-NOPERM User silo has no permissions"')
        self.check('r.Header.Get("X-Amz-Meta-Silo-Sha256")', 'r.Header.Get("X-Amz-Meta-Silo-Sha256")')
        self.check('{"HTTPS", "Silo.Example.TEST:443"}', '{"HTTPS", "Silo.Example.TEST:443"}')

    def test_renamed_where_prairie_renamed(self):
        self.check('"apns_topic":"org.siloserver.silo"', '"apns_topic":"org.prairieserver.prairie"')
        self.check(r'{\"apns_topic\": \"org.siloserver.silo\"}', r'{\"apns_topic\": \"org.prairieserver.prairie\"}')
        self.check('"org.siloserver.silo:/auth/callback"', '"org.siloserver.prairie:/auth/callback"')
        self.check("`silo:admin` and silo:events:ws-ticket:", "`prairie:admin` and prairie:events:ws-ticket:")
        self.check("uri=https%3A%2F%2Fsilo.example.test", "uri=https%3A%2F%2Fprairie.example.test")


class VersionBump(unittest.TestCase):
    """Both sides bumped a plugin manifest's version: keep the higher one."""

    def resolve(self, o, b, t):
        return ps.resolve_hunk([o.encode()], [b.encode()], [t.encode()])

    def test_upstream_higher(self):
        self.assertEqual(([b'  "version": "0.3.2",\n'], "version-max"),
                         self.resolve('  "version": "0.3.1",\n', '  "version": "0.3.0",\n', '  "version": "0.3.2",\n'))

    def test_prairie_higher_compares_numerically(self):
        self.assertEqual(([b'  "version": "1.10.0",\n'], "version-max"),
                         self.resolve('  "version": "1.10.0",\n', '  "version": "1.8.0",\n', '  "version": "1.9.9",\n'))

    def test_v_prefix_kept(self):
        self.assertEqual(([b'VERSION = "v1.3.0"\n'], "version-max"),
                         self.resolve('VERSION = "v1.2.4"\n', 'VERSION = "v1.2.3"\n', 'VERSION = "v1.3.0"\n'))

    def test_other_text_changed_needs_a_human(self):
        self.assertEqual((None, None), self.resolve('  "version": "0.3.1", "a": 1\n', '  "version": "0.3.0", "a": 0\n',
                                                    '  "version": "0.3.2", "a": 2\n'))

    def test_dependency_pins_need_a_human(self):
        self.assertEqual((None, None), self.resolve("\tgoogle.golang.org/grpc v1.70.0\n", "\tgoogle.golang.org/grpc v1.68.0\n",
                                                    "\tgoogle.golang.org/grpc v1.71.1\n"))

    def test_line_with_two_version_tokens_needs_a_human(self):
        self.assertEqual((None, None), self.resolve('version = "1.2.4" # since 1.0.0\n', 'version = "1.2.3" # since 1.0.0\n',
                                                    'version = "1.3.0" # since 1.0.1\n'))

    def test_autoresolve_counts_it(self):
        data = (b'{\n<<<<<<< a\n  "version": "1.2.23",\n||||||| b\n  "version": "1.2.21",\n=======\n'
                b'  "version": "1.2.30",\n>>>>>>> c\n}\n')
        out, left, stats = ps.autoresolve(data)
        self.assertEqual((b'{\n  "version": "1.2.30",\n}\n', 0, {"version-max": 1}), (out, left, stats))


class EdgeInsert(unittest.TestCase):
    """One side only added lines around an intact base; the other rewrote the base."""

    def lines(self, s):
        return [l.encode() for l in s.splitlines(keepends=True)]

    def resolve(self, o, b, t):
        return ps.resolve_hunk(self.lines(o), self.lines(b), self.lines(t))

    def test_upstream_paragraph_above_prairie_rewrite(self):
        res, how = self.resolve("New text.\n", "Old text.\nMore old.\n", "Intro.\n\nOld text.\nMore old.\n")
        self.assertEqual((b"Intro.\n\nNew text.\n", "edge-insert"), (b"".join(res), how))

    def test_prairie_addition_below_upstream_rewrite(self):
        res, how = self.resolve("x = 1\n# prairie\n", "x = 1\n", "x = 2\n")
        self.assertEqual((b"x = 2\n# prairie\n", "edge-insert"), (b"".join(res), how))

    def test_brand_words_still_match_the_base(self):
        res, how = self.resolve("Prairie rewritten.\n", "Silo worker.\n", "Added.\nPrairie worker.\n")
        self.assertEqual((b"Added.\nPrairie rewritten.\n", "edge-insert"), (b"".join(res), how))

    def test_deletion_next_to_addition_needs_a_human(self):
        self.assertEqual((None, None), self.resolve("", "Old.\n", "Added.\nOld.\n"))

    def test_addition_already_in_the_rewrite_needs_a_human(self):
        self.assertEqual((None, None), self.resolve("Added.\nNew.\n", "Old.\n", "Added.\nOld.\n"))

    def test_both_sides_changed_the_base_needs_a_human(self):
        self.assertEqual((None, None), self.resolve("A2.\n", "A.\n", "Added.\nA3.\n"))

    def test_blank_base_needs_a_human(self):
        self.assertEqual((None, None), self.resolve("one\n", "\n", "two\n\n"))


class PinLines(unittest.TestCase):
    def test_go_require_line_is_pinned_from_ours(self):
        data = b"require github.com/foo/bar v1.0.0\n"
        ours = b"require github.com/foo/bar v2.3.4\n"
        rx = ps.re.compile(b"require github.com/foo/bar v[0-9.]+")
        self.assertEqual(
            ps.pin_lines(data, ours, [rx]),
            b"require github.com/foo/bar v2.3.4\n",
        )

    def test_crlf_line_ending_is_preserved(self):
        data = b"require github.com/foo/bar v1.0.0\r\n"
        ours = b"require github.com/foo/bar v2.3.4\n"
        rx = ps.re.compile(b"require github.com/foo/bar v[0-9.]+")
        self.assertEqual(
            ps.pin_lines(data, ours, [rx]),
            b"require github.com/foo/bar v2.3.4\r\n",
        )

    def test_no_ours_match_leaves_line_unchanged(self):
        data = b"require github.com/foo/bar v1.0.0\n"
        ours = b"require github.com/other/bar v2.3.4\n"
        rx = ps.re.compile(b"require github.com/foo/bar v[0-9.]+")
        self.assertEqual(ps.pin_lines(data, ours, [rx]), data)

    def test_first_matching_ours_line_is_used(self):
        data = b"require github.com/foo/bar v1.0.0\n"
        ours = b"require github.com/foo/bar v2.0.0\nrequire github.com/foo/bar v3.0.0\n"
        rx = ps.re.compile(b"require github.com/foo/bar v[0-9.]+")
        self.assertEqual(
            ps.pin_lines(data, ours, [rx]),
            b"require github.com/foo/bar v2.0.0\n",
        )


class EvilMergeLines(unittest.TestCase):
    def test_line_present_in_both_sides_but_missing_from_result_is_reported(self):
        cat = FakeCat({
            "ours": "let total = a + b\nkeep()\n",
            "up": "  let total = a + b\n",
            "res": "keep()\n",
        })
        ours_t = {"file.swift": ("100644", "ours")}
        up_t = {"file.swift": ("100644", "up")}
        res_t = {"file.swift": ("100644", "res")}

        out = ps.evil_merge_lines(
            cat,
            ours_t,
            up_t,
            res_t,
            ["file.swift"],
            never,
        )
        self.assertEqual(out, {"file.swift": ["let total = a + b"]})

    def test_line_only_ours_had_is_not_reported(self):
        cat = FakeCat({
            "ours": "Silo Widget\n",
            "up": "Other Widget\n",
            "res": "",
        })
        ours_t = {"file.swift": ("100644", "ours")}
        up_t = {"file.swift": ("100644", "up")}
        res_t = {"file.swift": ("100644", "res")}

        out = ps.evil_merge_lines(
            cat,
            ours_t,
            up_t,
            res_t,
            ["file.swift"],
            never,
        )
        self.assertEqual(out, {})

    def test_brand_word_difference_counts_as_present_in_both(self):
        cat = FakeCat({
            "ours": "Silo Widget\n",
            "up": "Prairie Widget\n",
            "res": "",
        })
        ours_t = {"file.swift": ("100644", "ours")}
        up_t = {"file.swift": ("100644", "up")}
        res_t = {"file.swift": ("100644", "res")}

        out = ps.evil_merge_lines(
            cat,
            ours_t,
            up_t,
            res_t,
            ["file.swift"],
            never,
        )
        self.assertEqual(out, {"file.swift": ["Silo Widget"]})

    def test_result_containing_rebranded_line_is_not_reported(self):
        cat = FakeCat({
            "ours": "Silo Widget\n",
            "up": "Prairie Widget\n",
            "res": "Prairie Widget\n",
        })
        ours_t = {"file.swift": ("100644", "ours")}
        up_t = {"file.swift": ("100644", "up")}
        res_t = {"file.swift": ("100644", "res")}

        out = ps.evil_merge_lines(
            cat,
            ours_t,
            up_t,
            res_t,
            ["file.swift"],
            never,
        )
        self.assertEqual(out, {})


class CoverageGaps(unittest.TestCase):
    def test_added_declared_type_without_test_is_reported(self):
        t, cat = tree({
            "iosApp/iosApp/Networking/Foo.swift": "struct WidgetPoller {}\n",
        })
        gate = {
            "scope": ["iosApp/iosApp/Networking/*.swift"],
            "tests": ["iosApp/Tests/*.swift"],
        }
        out = ps.coverage_gaps(cat, gate, t, ["iosApp/iosApp/Networking/Foo.swift"])
        self.assertEqual(out, {"iosApp/iosApp/Networking/Foo.swift": ["WidgetPoller"]})

    def test_test_mentioning_declared_type_covers_it(self):
        t, cat = tree({
            "iosApp/iosApp/Networking/Foo.swift": "struct WidgetPoller {}\n",
            "iosApp/Tests/FooTests.swift": "func testWidgetPoller() { WidgetPoller() }\n",
        })
        gate = {
            "scope": ["iosApp/iosApp/Networking/*.swift"],
            "tests": ["iosApp/Tests/*.swift"],
        }
        out = ps.coverage_gaps(cat, gate, t, ["iosApp/iosApp/Networking/Foo.swift"])
        self.assertEqual(out, {})

    def test_test_list_mode_only_counts_tests_named_by_regex(self):
        t, cat = tree({
            "iosApp/iosApp/Networking/Foo.swift": "struct WidgetPoller {}\n",
            "iosApp/Tests/FooTests.swift": "func testWidgetPoller() { WidgetPoller() }\n",
            "iosApp/Tests/test_list.txt": "OtherTests\n",
        })
        gate = {
            "scope": ["iosApp/iosApp/Networking/*.swift"],
            "test_list": {
                "file": "iosApp/Tests/test_list.txt",
                "regex": r"FooTests",
                "path": "iosApp/Tests/{}.swift",
            },
        }
        out = ps.coverage_gaps(cat, gate, t, ["iosApp/iosApp/Networking/Foo.swift"])
        self.assertEqual(out, {"iosApp/iosApp/Networking/Foo.swift": ["WidgetPoller"]})

    def test_test_list_mode_counts_test_named_by_regex(self):
        t, cat = tree({
            "iosApp/iosApp/Networking/Foo.swift": "struct WidgetPoller {}\n",
            "iosApp/Tests/FooTests.swift": "func testWidgetPoller() { WidgetPoller() }\n",
            "iosApp/Tests/test_list.txt": "FooTests\n",
        })
        gate = {
            "scope": ["iosApp/iosApp/Networking/*.swift"],
            "test_list": {
                "file": "iosApp/Tests/test_list.txt",
                "regex": r"FooTests",
                "path": "iosApp/Tests/{}.swift",
            },
        }
        out = ps.coverage_gaps(cat, gate, t, ["iosApp/iosApp/Networking/Foo.swift"])
        self.assertEqual(out, {})

    def test_excludes_file_excludes_matching_source(self):
        t, cat = tree({
            "iosApp/iosApp/Networking/Foo.swift": "struct WidgetPoller {}\n",
            "iosApp/coverage_script.sh": 'exclude "/Networking/Foo.swift"\n',
        })
        gate = {
            "scope": ["iosApp/iosApp/Networking/*.swift"],
            "tests": ["iosApp/Tests/*.swift"],
            "excludes_file": "iosApp/coverage_script.sh",
        }
        out = ps.coverage_gaps(cat, gate, t, ["iosApp/iosApp/Networking/Foo.swift"])
        self.assertEqual(out, {})


class PrairieDependents(unittest.TestCase):
    def test_prairie_only_file_referencing_changed_upstream_type_is_reported(self):
        base_t = {
            "iosApp/iosApp/Networking/Session.swift": ("100644", "base_session"),
        }
        ours_t = {
            "iosApp/iosApp/Networking/Session.swift": ("100644", "base_session"),
            "iosApp/iosApp/Networking/PrairieHost.swift": ("100644", "host"),
        }
        up_t = {
            "iosApp/iosApp/Networking/Session.swift": ("100644", "up_session"),
        }
        cat = FakeCat({
            "base_session": "class SessionStore {}\n",
            "up_session": "class SessionStore {}\n",
            "host": "let store = SessionStore()\n",
        })

        out = ps.prairie_dependents(
            cat,
            base_t,
            ours_t,
            up_t,
            never,
        )
        self.assertEqual(
            out,
            {"iosApp/iosApp/Networking/PrairieHost.swift": ["iosApp/iosApp/Networking/Session.swift"]},
        )

    def test_unchanged_upstream_file_is_not_reported(self):
        base_t = {
            "iosApp/iosApp/Networking/Session.swift": ("100644", "session"),
        }
        ours_t = {
            "iosApp/iosApp/Networking/Session.swift": ("100644", "session"),
            "iosApp/iosApp/Networking/PrairieHost.swift": ("100644", "host"),
        }
        up_t = {
            "iosApp/iosApp/Networking/Session.swift": ("100644", "session"),
        }
        cat = FakeCat({
            "session": "class SessionStore {}\n",
            "host": "let store = SessionStore()\n",
        })

        out = ps.prairie_dependents(
            cat,
            base_t,
            ours_t,
            up_t,
            never,
        )
        self.assertEqual(out, {})


if __name__ == "__main__":
    unittest.main()


class EnvBypasses(unittest.TestCase):
    CFG = {"prefixes": ["PRAIRIE_", "SILO_"], "exclude": ["internal/envutil/*"]}

    def lines(self, body, extra=None, **cfg):
        t, cat = tree({"cmd/a/main.go": body, **(extra or {})})
        got = ps.env_bypasses(cat, {**self.CFG, **cfg}, t)
        self.assertLessEqual(set(got), {"cmd/a/main.go"})
        return [int(x.split(":")[0]) for x in got.get("cmd/a/main.go", [])]

    def test_no_rule_no_check(self):
        t, cat = tree({"a.go": 'os.Getenv("SILO_X")'})
        self.assertEqual({}, ps.env_bypasses(cat, None, t))

    def test_branded_literals_are_reported(self):
        self.assertEqual([1, 3], self.lines('os.Getenv("PRAIRIE_X")\nos.Getenv("PORT")\nos.LookupEnv("SILO_Y")\n'))

    def test_constants_resolve_in_their_package(self):
        extra = {"cmd/a/names.go": 'const (\n\tenvBucket = "PRAIRIE_BUCKET"\n\tenvPort string = "PORT"\n)\n',
                 "internal/cfg/n.go": 'const KeyVar = "PRAIRIE_KEY"\nconst Mode = "MODE"\n'}
        self.assertEqual([1, 3], self.lines(
            "os.Getenv(envBucket)\nos.Getenv(envPort)\nos.Getenv(cfg.KeyVar)\nos.Getenv(cfg.Mode)\n", extra))

    def test_unresolved_names_are_reported(self):
        self.assertEqual([1, 2, 3], self.lines(
            "os.Getenv(v.name)\nos.Getenv(param)\nos.Getenv(strings.TrimSpace(x))\n"))

    def test_the_reader_passed_as_a_value_is_reported(self):
        self.assertEqual([1, 2, 4], self.lines(
            'tuning.Parse(os.Getenv)\nLookupSecret(os.Getenv, name)\nLookupSecret(os.Getenv, "DATABASE_URL")\n'
            'LookupSecret(os.Getenv, "PRAIRIE_KEY")\n'))

    def test_comments_tests_and_excluded_paths_are_ignored(self):
        bad = 'os.Getenv("PRAIRIE_X")\n'
        self.assertEqual([4], self.lines("// os.Getenv(x)\n/* os.Getenv(y)\n*/\n" + bad,
                                         {"cmd/a/main_test.go": bad, "internal/envutil/env.go": bad}))

    def test_a_url_in_a_string_is_not_a_comment(self):
        self.assertEqual([1], self.lines('get("http://x", os.Getenv("PRAIRIE_X"))\n'))

    def test_allow_matches_path_and_line(self):
        body = 'os.Getenv("PRAIRIE_X")\nos.Getenv("PRAIRIE_Y")\n'
        self.assertEqual([2], self.lines(body, allow=[["cmd/a/*", "PRAIRIE_X"]]))
        self.assertEqual([1, 2], self.lines(body, allow=[["cmd/b/*", "PRAIRIE_X"]]))


class TsPrivateDecls(unittest.TestCase):
    def test_module_private_ts_declarations_are_not_dangling(self):
        ours, cat = tree({"web/a.ts": "export interface ServerReading { x: number }\n"})
        res = {"web/b.ts": ("100644", "web/b.ts")}
        cat.files["web/b.ts"] = "interface ServerReading { x: number }\nexport function f(r: ServerReading) { return r.x }\n"
        self.assertEqual({}, ps.dangling_symbols(cat, ours, {}, res, never))


class GitRepo(unittest.TestCase):
    """A throwaway repo as the current directory (prairie_sync runs git in the cwd)."""

    def setUp(self):
        old = os.getcwd()
        self.addCleanup(os.chdir, old)
        os.chdir(tempfile.mkdtemp())
        for args in (["init", "-q"], ["config", "user.email", "t@example.com"], ["config", "user.name", "t"],
                     ["config", "core.autocrlf", "false"]):
            ps.git(*args)

    def write(self, files):
        for p, data in files.items():
            if data is None:
                os.remove(p)
                continue
            os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
            with open(p, "w", newline="\n") as f:
                f.write(data)

    def commit(self, files, msg="c"):
        self.write(files)
        ps.git("add", "-A")
        ps.git("commit", "-q", "-m", msg)
        return ps.rev("HEAD")


class Rules:
    renames = {}
    keep_tests = ["*_test.go"]


OLD_BUDGET = "".join(f"func old{i}() int {{ return {i} }}\n" for i in range(40))


class SplitRenames(GitRepo):
    def split(self):
        base = self.commit({"budget.go": OLD_BUDGET})
        os.rename("budget.go", "decode_budget.go")
        ours = self.commit({"decode_budget.go": OLD_BUDGET + "func extra() {}\n",
                            "budget.go": "package x\nfunc NewBudget() {}\n"})
        return base, ours

    def test_split_rename_is_detected(self):
        base, ours = self.split()
        self.assertEqual({"budget.go": "decode_budget.go"}, ps.split_renames(Rules(), base, ours))

    def test_plain_rename_is_left_to_git(self):
        base = self.commit({"budget.go": OLD_BUDGET})
        os.rename("budget.go", "decode_budget.go")
        ours = self.commit({})
        self.assertEqual({}, ps.split_renames(Rules(), base, ours))

    def test_rules_renames_only_apply_to_paths_that_moved(self):
        base, ours = self.split()
        r = Rules()
        r.renames = {"x.go": "y.go"}
        self.assertEqual({"budget.go": "decode_budget.go"}, ps.split_renames(r, base, ours))

    def test_move_paths_moves_and_skips_taken_paths(self):
        base = self.commit({"budget.go": OLD_BUDGET, "taken.go": "x\n", "keep.go": "y\n"})
        moved = ps.tree_map(ps.move_paths(base, {"budget.go": "decode_budget.go", "keep.go": "taken.go"}, "m"))
        self.assertEqual({"decode_budget.go", "taken.go", "keep.go"}, set(moved))

    def test_merge_puts_upstream_edits_in_the_moved_file(self):
        base = self.commit({"budget.go": OLD_BUDGET})
        ps.git("branch", "up")
        os.rename("budget.go", "decode_budget.go")
        ours = self.commit({"budget.go": "package x\nfunc NewBudget() {}\n"})
        ps.git("checkout", "-q", "up")
        up = self.commit({"budget.go": OLD_BUDGET.replace("old7()", "renamed7()")})
        moves = ps.split_renames(Rules(), base, ours)
        bp = ps.move_paths(base, moves, "b")
        upp = ps.move_paths(up, moves, "u", parent=bp)
        out = ps.git("merge-tree", "--write-tree", f"--merge-base={bp}", ours, upp, check=False)
        self.assertEqual(0, out.returncode, out.stdout)
        tree = out.stdout.decode().split()[0]
        self.assertIn(b"renamed7()", ps.git("show", f"{tree}:decode_budget.go").stdout)
        self.assertEqual(b"package x\nfunc NewBudget() {}\n", ps.git("show", f"{tree}:budget.go").stdout)


class UpstreamImages(GitRepo):
    def rules(self, **extra):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump({"content": [["silo", "prairie"], ["Silo", "Prairie"]], **extra}, f)
        self.addCleanup(os.remove, f.name)
        return ps.Rebrander(f.name)

    def test_which_paths_are_images(self):
        rb = self.rules()
        for p in ("web/public/logo.svg", "a/ICON.PNG", "A.xcassets/PrairieMark.imageset/Contents.json",
                  "app/res/drawable/prairie_mark.xml", "app/res/drawable-night/prairie_wordmark.xml",
                  "app/res/mipmap-anydpi-v26/ic_launcher.xml", "app/res/drawable/ic_launcher_foreground.xml",
                  "app/res/raw/startup_splash.json", "app/res/raw/startup_splash_tv.mp4"):
            self.assertTrue(rb.image(p), p)
        for p in ("web/src/Logo.tsx", "app/PrairieWordmark.kt", "app/res/drawable/ic_bookmark.xml",
                  "app/res/values/colors.xml", "docs/images/README.md", "A.xcassets/Accent.colorset/Contents.json"):
            self.assertFalse(rb.image(p), p)

    def test_upstream_images_are_neither_changed_nor_added(self):
        rb = self.rules(take_images=["fixtures/*"])
        base = self.commit({"silo-mark.svg": "silo v1\n", "gone.png": "silo\n", "a.txt": "a\n"})
        up = self.commit({"silo-mark.svg": "silo v2\n", "gone.png": "silo 2\n", "new.png": "silo\n",
                          "fixtures/f.png": "plain\n", "a.txt": "b\n"})
        ours = self.commit({"silo-mark.svg": None, "gone.png": None, "new.png": None, "fixtures/f.png": None,
                            "prairie-mark.svg": "sunrise\n", "a.txt": "a\n"})
        ot = ps.tree_map(ours)
        res = ps.tree_map(ps.rebranded_commit(rb, ps.Cat(), up, "refs/t/up", "up", ours_tree=ot))
        self.assertEqual({"prairie-mark.svg", "fixtures/f.png", "a.txt"}, set(res))
        self.assertEqual(ot["prairie-mark.svg"], res["prairie-mark.svg"])
        self.assertEqual({"new": ["new.png"], "changed": ["prairie-mark.svg"]}, ps.skipped_images(rb, base, up, ot))

    def test_upstream_renaming_or_deleting_an_image_keeps_prairies(self):
        rb = self.rules()
        base = self.commit({"logo.svg": "silo\n", "old.png": "silo\n", "a.txt": "a\n"})
        ps.git("branch", "up")
        ours = self.commit({"logo.svg": "sunrise\n", "old.png": "sunrise 2\n"})
        ps.git("checkout", "-q", "up")
        up = self.commit({"logo.svg": None, "old.png": None, "logo-new.svg": "silo\n", "a.txt": "b\n"})
        ot = ps.tree_map(ours)
        bp = ps.rebranded_commit(rb, ps.Cat(), base, "refs/t/base", "base", ours_tree=ot)
        upp = ps.rebranded_commit(rb, ps.Cat(), up, "refs/t/up", "up", parent=bp, ours_tree=ot)
        out = ps.git("merge-tree", "--write-tree", f"--merge-base={bp}", ours, upp, check=False)
        self.assertEqual(0, out.returncode, out.stdout)
        res = ps.tree_map(out.stdout.decode().split()[0])
        self.assertEqual({"logo.svg", "old.png", "a.txt"}, set(res))
        self.assertEqual((ot["logo.svg"], ot["old.png"]), (res["logo.svg"], res["old.png"]))
        self.assertNotEqual(ot["a.txt"], res["a.txt"])


class RemovedTests(GitRepo):
    def test_test_dropped_from_a_package_that_keeps_code_is_reported(self):
        ours = self.commit({"pkg/a.go": "package pkg\n", "pkg/a_test.go": "package pkg\n",
                            "gone/b.go": "package gone\n", "gone/b_test.go": "package gone\n"})
        res = self.commit({"pkg/a_test.go": None, "gone/b.go": None, "gone/b_test.go": None})
        self.assertEqual(["pkg/a_test.go"], ps.removed_tests(Rules(), ours, res))


class KeptPrairieTests(GitRepo):
    def resolve(self, path):
        base = self.commit({path: "package a\n\nfunc TestA() {}\n", "a.go": "package a\n"})
        ps.git("branch", "up")
        ours = self.commit({path: "package a\n\nfunc TestA() {}\nfunc TestPrairie() {}\n"})
        ps.git("checkout", "-q", "up")
        up = self.commit({path: None})
        out = ps.git("merge-tree", "--write-tree", "--name-only", "--no-messages", f"--merge-base={base}", ours, up,
                     check=False).stdout.decode().split()
        r = Rules()
        r.regen = []
        return ps.autoresolve_tree(r, ps.Cat(), out[0], out[1:], up, base, ours), ours

    def test_upstream_deleting_a_test_prairie_changed_keeps_prairies_test(self):
        (tree, left, stats), ours = self.resolve("a_test.go")
        self.assertEqual([], left)
        self.assertEqual(["a_test.go"], stats["kept_prairie_tests"])
        self.assertEqual(ps.tree_map(ours)["a_test.go"], ps.tree_map(tree)["a_test.go"])

    def test_upstream_deleting_other_prairie_changed_files_still_wins(self):
        (tree, left, stats), _ = self.resolve("a_helper.go")
        self.assertNotIn("a_helper.go", ps.tree_map(tree))
        self.assertEqual(1, len(stats["upstream_deleted_prairie_modified"]))
