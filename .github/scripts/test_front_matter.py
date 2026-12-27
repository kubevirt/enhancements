"""Unit tests for front_matter.py."""
import unittest

from front_matter import extract_front_matter, is_meta_vep, is_template


class TestExtractFrontMatter(unittest.TestCase):
    def test_valid_front_matter_returns_dict(self):
        text = "---\ntitle: Test VEP\nvep-number: 42\n---\n\n# Body\n"
        self.assertEqual(
            extract_front_matter(text),
            {"title": "Test VEP", "vep-number": 42},
        )

    def test_crlf_line_endings_are_supported(self):
        text = "---\r\ntitle: Test VEP\r\n---\r\n# Body\r\n"
        self.assertEqual(extract_front_matter(text), {"title": "Test VEP"})

    def test_empty_front_matter_returns_empty_dict(self):
        text = "---\n---\n# Body\n"
        self.assertEqual(extract_front_matter(text), {})

    def test_none_input_returns_none(self):
        self.assertIsNone(extract_front_matter(None))

    def test_document_without_front_matter_returns_none(self):
        self.assertIsNone(extract_front_matter("# VEP #123: Legacy VEP\n"))

    def test_unclosed_front_matter_returns_none(self):
        self.assertIsNone(extract_front_matter("---\ntitle: Unclosed\n"))

    def test_invalid_yaml_syntax_returns_invalid_yaml_sentinel(self):
        text = "---\ntitle: [unterminated\n---\n"
        self.assertEqual(extract_front_matter(text), "invalid-yaml")

    def test_non_mapping_yaml_returns_invalid_yaml_sentinel(self):
        text = "---\n- item1\n- item2\n---\n"
        self.assertEqual(extract_front_matter(text), "invalid-yaml")

    def test_body_horizontal_rules_are_ignored(self):
        text = "---\ntitle: Test\n---\n\nIntro\n\n---\n\nMore body\n"
        self.assertEqual(extract_front_matter(text), {"title": "Test"})


class TestPathHelpers(unittest.TestCase):
    def test_is_meta_vep(self):
        self.assertTrue(is_meta_vep("veps/meta-VEPs/282-gov/vep.md"))
        self.assertFalse(is_meta_vep("veps/sig-compute/10-foo/vep.md"))

    def test_is_template(self):
        self.assertTrue(is_template("veps/NNNN-vep-template/vep.md"))
        self.assertFalse(is_template("veps/sig-network/10-foo/vep.md"))


if __name__ == "__main__":
    unittest.main()
