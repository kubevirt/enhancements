"""Parsing helpers for VEP YAML front matter."""
import yaml


def extract_front_matter(text):
    """Returns the parsed front matter dict, None if absent, or "invalid-yaml"."""
    if text is None:
        return None
    lines = text.splitlines()
    if not lines or lines[0].rstrip() != "---":
        return None
    end_idx = next(
        (i for i in range(1, len(lines)) if lines[i].rstrip() == "---"), None
    )
    if end_idx is None:
        return None
    block = "\n".join(lines[1:end_idx])
    try:
        parsed = yaml.safe_load(block)
    except yaml.YAMLError:
        return "invalid-yaml"
    if parsed is None:
        return {}
    if not isinstance(parsed, dict):
        return "invalid-yaml"
    return parsed


def is_meta_vep(path):
    return path.startswith("veps/meta-VEPs/")


def is_template(path):
    return path == "veps/NNNN-vep-template/vep.md"
