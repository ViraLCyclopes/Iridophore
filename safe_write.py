"""Atomic, verified file replacement, and a semantic view of FGM XML to verify against.

WHY. Every editor save used to write straight onto its destination. A serializer that died halfway
left a truncated .fgm, and "Save As" over an existing file edited THAT file -- so the output mixed
the destination's hidden attributes with the opened file's edits. The rule now, for every save:

    1. write a sibling temporary file (same folder, so the final rename cannot cross drives)
    2. reload and validate the temporary file
    3. only then `os.replace` it over the destination

A failure at any step leaves the destination's bytes untouched and removes the temporary file.
The caller updates its own state (current path, saved flag) only after `atomic_write` returns.

WHAT "PRESERVED" MEANS. Comparing bytes or file sizes is useless -- cobra-tools re-serialises the
whole tree and respells floats (0.1 -> 0.10000000149011612). `fgm_semantics` flattens the XML into
one entry per NAMED element (every attribinfo/textureinfo carries a `name`), with numbers compared
as float32 bit patterns. Two files agree when the game would read the same values from them.

Run:  python safe_write.py   -> selftest ok
"""
import os
import struct
import tempfile
import xml.etree.ElementTree as ET


def atomic_write(dest, write, validate=None):
    """`write(tmp_path)` then `validate(tmp_path)`, then replace `dest`. Returns `dest`.

    Raises whatever `write`, `validate` or the replacement raised; in every such case `dest` is
    unchanged and the temporary file is gone.
    """
    dest = os.path.abspath(dest)
    folder = os.path.dirname(dest)
    stem, ext = os.path.splitext(os.path.basename(dest))
    # keep the real extension last: some loaders look at it
    fd, tmp = tempfile.mkstemp(prefix=".%s.saving-" % stem, suffix=ext, dir=folder)
    os.close(fd)
    try:
        write(tmp)
        if validate is not None:
            validate(tmp)
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return dest


def same_file(a, b):
    """True when two paths name the same file (existing or not). Case- and `..`-insensitive."""
    if not a or not b:
        return False
    try:
        if os.path.exists(a) and os.path.exists(b):
            return os.path.samefile(a, b)
    except OSError:
        pass
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


# -- semantic comparison -------------------------------------------------------------------
def _token(tok):
    try:
        return ("f32", struct.pack("<f", float(tok)))
    except (ValueError, OverflowError):
        return ("s", tok)


def _norm_text(text):
    toks = (text or "").replace(",", " ").split()
    return tuple(_token(t) for t in toks)


def _subtree(elem):
    attrs = tuple(sorted((k, _norm_text(v)) for k, v in elem.attrib.items()))
    kids = tuple(_subtree(c) for c in elem)
    return (elem.tag, attrs, _norm_text(elem.text), kids)


def fgm_semantics(path):
    """{element path: canonical value} for an FGM XML file (or an already parsed root Element).

    Named elements (`<attribinfo name=...>`) are one entry each, holding their whole subtree.
    Unnamed containers contribute their own attributes only, so a changed shader name or game tag
    is still caught.
    """
    root = path if isinstance(path, ET.Element) else ET.parse(path).getroot()
    out = {}

    def walk(elem, prefix):
        seen = {}
        for child in elem:
            name = child.get("name")
            if name is not None:
                key = "%s%s[%s]" % (prefix, child.tag, name)
                if key in out:
                    key = "%s#%d" % (key, sum(1 for k in out if k.startswith(key)))
                out[key] = _subtree(child)
            elif not child.attrib and not _norm_text(child.text) and len(child) == 0:
                # An EMPTY unnamed container is the same as an absent one: cobra-tools writes
                # `<textures/>` into every texture-less FGM it saves, and both read as zero entries.
                continue
            else:
                n = seen.get(child.tag, 0)
                seen[child.tag] = n + 1
                key = "%s%s" % (prefix, child.tag) + ("#%d" % n if n else "")
                out[key] = (tuple(sorted((k, _norm_text(v)) for k, v in child.attrib.items())),
                            _norm_text(child.text))
                walk(child, key + "/")

    out[""] = (root.tag, tuple(sorted((k, _norm_text(v)) for k, v in root.attrib.items())))
    walk(root, "")
    return out


def semantic_diff(a, b):
    """{path: (a_value, b_value)} for every entry that differs (None = absent on that side)."""
    return {k: (a.get(k), b.get(k)) for k in sorted(set(a) | set(b)) if a.get(k) != b.get(k)}


def require_only_changed(source_path, output_path, allowed):
    """Raise ValueError unless `output_path` differs from `source_path` only in `allowed` names.

    `allowed` is a set of element names (e.g. attribute names the editor owns). Anything else that
    changed -- a dropped texture, a reformatted value the editor never touched -- is a failed save.
    """
    diff = semantic_diff(fgm_semantics(source_path), fgm_semantics(output_path))
    bad = [k for k in diff
           if not (k.endswith("]") and k.rsplit("[", 1)[-1][:-1] in allowed)]
    if bad:
        raise ValueError("save would change %d value(s) the editor does not own: %s"
                         % (len(bad), ", ".join(bad[:6]) + (" ..." if len(bad) > 6 else "")))


def selftest():
    import shutil
    d = tempfile.mkdtemp()
    try:
        dest = os.path.join(d, "a.fgm")
        with open(dest, "w") as fh:
            fh.write('<F s="1"><attributes><attribinfo name="p"><value>0.1</value></attribinfo>'
                     '</attributes></F>')
        other = os.path.join(d, "b.fgm")
        with open(other, "w") as fh:
            fh.write('<F s="1.0"><attributes><attribinfo name="p"><value>0.10000000149011612'
                     '</value></attribinfo></attributes></F>')
        assert semantic_diff(fgm_semantics(dest), fgm_semantics(other)) == {}
        require_only_changed(dest, other, set())
        assert same_file(dest, os.path.join(d, ".", "A.FGM")) or os.name != "nt"
        try:
            atomic_write(dest, lambda t: open(t, "w").write("x"),
                         validate=lambda t: (_ for _ in ()).throw(ValueError("no")))
        except ValueError:
            pass
        assert "0.1" in open(dest).read()
        assert sorted(os.listdir(d)) == ["a.fgm", "b.fgm"], os.listdir(d)
    finally:
        shutil.rmtree(d, ignore_errors=True)
    print("selftest ok")


if __name__ == "__main__":
    selftest()
