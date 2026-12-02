import hashlib
import json
import re
import string
import unicodedata
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
README = (ROOT / "README.md").read_text()
WHITEPAPER = (ROOT / "docs/technical-whitepaper.md").read_text()
OPERATIONS = (ROOT / "docs/operations-manual.md").read_text()
DEVELOPMENT = (ROOT / "docs/development-manual.md").read_text()
STACK_INDEX = (ROOT / "docs/technology-stack-index.md").read_text()
OPEN_EBS = (ROOT / "docs/whitepaper/16-storage-openebs.md").read_text()
DATA_ADDONS = (ROOT / "docs/whitepaper/17-storage-middleware-addons.md").read_text()
OPEN_EBS_ROLE_README = (
    ROOT / "roles/cluster-addon/templates/openebs/readme.md"
).read_text()
CUSTOMER_MARKDOWN = (ROOT / "README.md", *sorted((ROOT / "docs").rglob("*.md")))


def prose_lines(document):
    """Yield Markdown lines with fenced and inline code removed."""
    fence_marker = None
    fence_length = 0
    for line_number, line in enumerate(document.read_text(encoding="utf-8").splitlines(), 1):
        fence = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if fence:
            marker = fence.group(1)
            if fence_marker is None:
                fence_marker = marker[0]
                fence_length = len(marker)
            elif (
                marker[0] == fence_marker
                and len(marker) >= fence_length
                and not fence.group(2).strip()
            ):
                fence_marker = None
                fence_length = 0
            continue
        if fence_marker is None:
            yield line_number, re.sub(r"(`+).*?\1", "CODE", line)
    if fence_marker is not None:
        raise AssertionError(f"unclosed Markdown fence in {document.relative_to(ROOT)}")


def is_markdown_punctuation(character):
    return character in string.punctuation or unicodedata.category(character).startswith("P")


class DocumentationContractTests(unittest.TestCase):
    def test_customer_mermaid_sources_have_matching_browser_render_evidence(self):
        """Reuse actual renders only for identical sources; this is not a renderer."""
        # Discover supplements without editing or replacing frozen reports.
        reports = sorted((ROOT / "tests/evidence").glob("documentation-mermaid-*.json"))
        self.assertTrue(reports, "missing browser-render reports")
        rows = []
        for path in reports:
            report = json.loads(path.read_text())
            self.assertEqual(report["failed"], 0, f"Mermaid render failures in {path.name}")
            self.assertTrue(report["renderer"])
            self.assertEqual(report["total"], len(report["results"]))
            rows.extend(report["results"])

        # Reuse the Ceph example's canonical accepted receipt in place.
        ceph = json.loads((ROOT / "tests/evidence/ceph-production-by-id-v1366.json").read_text())
        render = ceph["documentation"]["static_and_render"]
        self.assertEqual(render["blocks"]["mermaid"], 1)
        self.assertTrue(render["renderers"])
        for renderer in render["renderers"]:
            self.assertEqual(renderer["status"], "pass")
            self.assertTrue(renderer["version"])
            self.assertTrue(renderer["chrome"])
            for field in ("source_sha256", "renderer_sha256", "svg_sha256", "png_sha256"):
                self.assertRegex(renderer[field], r"^[0-9a-f]{64}$")
        self.assertEqual(len({r["source_sha256"] for r in render["renderers"]}), 1)
        rows.append({
            "repository": "kubeauto", "path": render["path"], "index": 1,
            "sha256": render["renderers"][0]["source_sha256"],
            "svg_sha256": render["renderers"][0]["svg_sha256"], "ok": True,
        })
        reviewed = {}
        for row in rows:
            if row["repository"] == "kubeauto" and (
                row["path"] == "README.md" or row["path"].startswith("docs/")
            ):
                self.assertTrue(row["ok"], row)
                self.assertRegex(row["svg_sha256"], r"^[0-9a-f]{64}$")
                self.assertRegex(row["sha256"], r"^[0-9a-f]{64}$")
                key = (row["path"], row["index"])
                # Keep earlier sources when a later run renders a changed graph.
                reviewed.setdefault(key, set()).add(row["sha256"])
        actual = {}
        block = re.compile(r"(?ms)^ {0,3}```mermaid[^\S\n]*\n(.*?)^ {0,3}```[^\S\n]*$")
        for document in CUSTOMER_MARKDOWN:
            content = document.read_text(encoding="utf-8")
            diagrams = block.findall(content)
            self.assertEqual(len(diagrams), len(re.findall(
                r"(?m)^ {0,3}(?:`{3,}|~{3,})mermaid\s*$", content
            )), f"unaccounted Mermaid fence: {document.relative_to(ROOT)}")
            for index, source in enumerate(diagrams, 1):
                actual[(str(document.relative_to(ROOT)), index)] = hashlib.sha256(
                    source.encode()
                ).hexdigest()
        self.assertTrue(actual)
        self.assertEqual(sorted(actual.keys() - reviewed.keys()), [], "missing render evidence")
        self.assertEqual(sorted(reviewed.keys() - actual.keys()), [], "render evidence for missing diagram")
        for key, source_sha in actual.items():
            self.assertIn(source_sha, reviewed[key], f"changed Mermaid source requires rendering: {key}")

    def test_customer_markdown_avoids_optional_math_renderers(self):
        """Keep customer docs portable across GitHub and desktop Markdown readers."""
        math_fence = re.compile(r"(?im)^ {0,3}(?:`{3,}|~{3,})math\s*$")
        inline_math = re.compile(r"(?<!\\)\$(?![\s$])[^$\n]+?(?<![\s\\])\$")
        tex_markup = re.compile(
            r"\\[()[\]]|\\(?:operatorname|frac|left|right|lfloor|rfloor|text)\b"
        )
        for document in CUSTOMER_MARKDOWN:
            self.assertIsNone(
                math_fence.search(document.read_text(encoding="utf-8")),
                f"optional math fence in {document.relative_to(ROOT)}",
            )
            for line_number, line in prose_lines(document):
                for pattern in (inline_math, tex_markup):
                    self.assertIsNone(
                        pattern.search(line),
                        f"optional math markup in "
                        f"{document.relative_to(ROOT)}:{line_number}",
                    )

    def test_customer_markdown_strong_emphasis_delimiters_can_open_and_close(self):
        """Enforce GFM left- and right-flanking rules for strong emphasis."""
        strong = re.compile(r"\*\*([^*\n]+?)\*\*")
        for document in CUSTOMER_MARKDOWN:
            for line_number, line in prose_lines(document):
                for match in strong.finditer(line):
                    content = match.group(1)
                    preceding = line[match.start() - 1] if match.start() else "\n"
                    following = line[match.end()] if match.end() < len(line) else "\n"
                    can_open = not content[0].isspace() and (
                        not is_markdown_punctuation(content[0])
                        or preceding.isspace()
                        or is_markdown_punctuation(preceding)
                    )
                    can_close = not content[-1].isspace() and (
                        not is_markdown_punctuation(content[-1])
                        or following.isspace()
                        or is_markdown_punctuation(following)
                    )
                    self.assertTrue(
                        can_open and can_close,
                        f"strong emphasis delimiter violates GFM rules in "
                        f"{document.relative_to(ROOT)}:{line_number}: {match.group(0)}",
                    )

    def test_openebs_customer_entry_points_are_linked(self):
        for text in (README, WHITEPAPER, OPERATIONS, DEVELOPMENT, STACK_INDEX):
            self.assertIn("16-storage-openebs.md", text)
        self.assertIn("technology-stack-index.md", README)
        self.assertIn("technology-stack-index.md", WHITEPAPER)

    def test_openebs_whitepaper_covers_required_delivery_questions(self):
        required = (
            "Local PV Hostpath",
            "Local PV LVM",
            "WaitForFirstConsumer",
            "openebs_lvm_enabled",
            "allowedTopologies",
            "thin provisioning",
            "所有节点都没有 VG",
            "同时启用会冲突吗",
            "不自带跨节点数据副本",
            "真实 PVC `Bound`、Pod 挂载、写入、读取",
        )
        for phrase in required:
            self.assertIn(phrase, OPEN_EBS)

    def test_openebs_versions_and_parameter_precedence_are_explicit(self):
        for phrase in ("4.3.2", "4.3.0", "1.7.0", "volgroup", "vgpattern"):
            self.assertIn(phrase, OPEN_EBS)
            self.assertIn(phrase, DEVELOPMENT)
        self.assertIn("`volgroup` 优先", OPEN_EBS)

    def test_operations_has_data_path_and_failure_sop(self):
        required = (
            "OpenEBS 生产运维",
            "Hostpath PVC 读写验收",
            "LVM PVC 读写验收",
            "只有部分节点提供 LVM",
            "PVC Pending 故障树",
            "thin pool 容量与扩容",
            "备份、删除与卸载",
            "现场签收表",
        )
        for phrase in required:
            self.assertIn(phrase, OPERATIONS)

    def test_other_storage_and_middleware_boundaries_are_documented(self):
        required = (
            "不支持 volume capacity limit",
            "不提供 NFS 服务",
            "requiredDuringSchedulingIgnoredDuringExecution",
            "外部 MySQL",
            "rocketmq_replica_per_group",
            "异步 CR 协调",
            "生产带唯一 ID 的消息",
        )
        for phrase in required:
            self.assertIn(phrase, DATA_ADDONS)
        self.assertIn("17-storage-middleware-addons.md", README)
        self.assertIn("17-storage-middleware-addons.md", STACK_INDEX)

    def test_thin_pool_size_is_not_documented_as_fixed_default(self):
        misleading = re.compile(r"默认\s*vg_k8s_thinpool\s*只有\s*10G", re.IGNORECASE)
        self.assertIsNone(misleading.search(OPEN_EBS))
        self.assertIsNone(misleading.search(OPERATIONS))
        self.assertIsNone(misleading.search(OPEN_EBS_ROLE_README))
        self.assertIn("不是固定默认 10Gi", OPEN_EBS_ROLE_README)

    def test_customer_document_local_links_resolve(self):
        docs = (
            ROOT / "README.md",
            ROOT / "docs/technical-whitepaper.md",
            ROOT / "docs/operations-manual.md",
            ROOT / "docs/development-manual.md",
            ROOT / "docs/technology-stack-index.md",
            ROOT / "docs/whitepaper/12-addons-observability.md",
            ROOT / "docs/whitepaper/16-storage-openebs.md",
            ROOT / "docs/whitepaper/17-storage-middleware-addons.md",
            ROOT / "docs/whitepaper/A-version-matrix.md",
        )
        link_pattern = re.compile(r"\[[^]]+\]\(([^)]+)\)")
        for document in docs:
            for target in link_pattern.findall(document.read_text()):
                if "://" in target or target.startswith("#"):
                    continue
                path = target.split("#", 1)[0]
                resolved = (document.parent / path).resolve()
                self.assertTrue(
                    resolved.exists(),
                    f"broken local link in {document.relative_to(ROOT)}: {target}",
                )


if __name__ == "__main__":
    unittest.main()
