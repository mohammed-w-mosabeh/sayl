import io
import os
import shutil
import stat
import subprocess
import tarfile
import threading
import zipfile
from pathlib import Path

import pytest

from daemon.after import extract as module
from daemon.after.extract import HEADER_LIMIT, ExtractError, Limits, Stopped, extract, suffix

SEVEN = shutil.which("7zz") or shutil.which("7z")


def needs(program: str | None, name: str) -> pytest.MarkDecorator:
    """Skip without a program, except in CI: there a skipped test would go unnoticed."""
    absent = program is None and not os.environ.get("SAYL_REQUIRE_TOOLS")
    return pytest.mark.skipif(absent, reason=f"{name} is not installed")


needs_seven = needs(SEVEN, "7z")
SMALL = Limits(keep_free=0)


def entry(
    name: str, kind: bytes = tarfile.REGTYPE, link: str = "", mode: int = 0o644
) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type, info.linkname, info.mode = kind, link, mode
    return info


def make_tar(path: Path, *entries: tuple[tarfile.TarInfo, bytes], mode: str = "w:gz") -> Path:
    with tarfile.open(path, mode) as out:  # type: ignore[call-overload]
        for info, data in entries:
            info.size = len(data)
            out.addfile(info, io.BytesIO(data))
    return path


def make_zip(path: Path, files: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as out:
        for name, data in files.items():
            out.writestr(name, data)
    return path


def refused(archive: Path, match: str, limits: Limits = SMALL) -> None:
    """The archive is refused, and nothing is left or changed around it."""
    before = sorted(archive.parent.rglob("*"))
    with pytest.raises(ExtractError, match=match):
        extract(archive, limits)
    assert sorted(archive.parent.rglob("*")) == before


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("a.zip", ".zip"),
        ("A.TAR.GZ", ".tar.gz"),
        ("a.tzst", ".tzst"),
        ("a.b.7z", ".7z"),
        ("a.gz", ""),
        ("a.deb", ""),
        (".zip", ""),
    ],
)
def test_suffix(name: str, expected: str) -> None:
    assert suffix(name) == expected


def test_zip(tmp_path: Path) -> None:
    archive = make_zip(tmp_path / "photos.zip", {"a.txt": b"one", "sub/b.txt": b"two"})
    assert extract(archive, SMALL) == tmp_path / "photos"
    assert (tmp_path / "photos/a.txt").read_bytes() == b"one"
    assert (tmp_path / "photos/sub/b.txt").read_bytes() == b"two"
    assert {p.name for p in tmp_path.iterdir()} == {"photos.zip", "photos"}


def test_never_overwrites(tmp_path: Path) -> None:
    (tmp_path / "photos").mkdir()
    (tmp_path / "photos/mine").write_text("mine")
    archive = make_zip(tmp_path / "photos.zip", {"a.txt": b"one", "b.txt": b"two"})
    assert extract(archive, SMALL) == tmp_path / "photos (1)"
    assert (tmp_path / "photos/mine").read_text() == "mine"


@pytest.mark.parametrize("ending", ["tar", "tar.gz", "tar.bz2", "tar.xz"])
def test_tar_keeps_its_folder_links_and_mode(tmp_path: Path, ending: str) -> None:
    mode = "w" if ending == "tar" else f"w:{ending.partition('.')[2]}"
    archive = make_tar(
        tmp_path / f"download.{ending}",
        (entry("app-1.0/", tarfile.DIRTYPE, mode=0o755), b""),
        (entry("app-1.0/run", mode=0o6755), b"#!/bin/sh"),
        (entry("app-1.0/latest", tarfile.SYMTYPE, "run"), b""),
        (entry("app-1.0/same", tarfile.LNKTYPE, "app-1.0/run"), b""),
        mode=mode,
    )
    folder = extract(archive, SMALL)
    assert folder == tmp_path / "app-1.0"
    assert (folder / "latest").readlink() == Path("run")
    assert (folder / "same").read_bytes() == b"#!/bin/sh"
    assert (folder / "same").stat().st_ino != (folder / "run").stat().st_ino
    assert stat.S_IMODE((folder / "run").stat().st_mode) & 0o7100 == 0o100  # No setuid.


@pytest.mark.parametrize("name", ["../evil", "/tmp/evil", "a/../../evil", "a/.."])  # noqa: S108
def test_names_that_lead_out(tmp_path: Path, name: str) -> None:
    refused(make_tar(tmp_path / "a.tar.gz", (entry(name), b"x")), "outside its folder")
    refused(make_zip(tmp_path / "a.zip", {name: b"x"}), "outside its folder")


def test_windows_name_that_leads_out(tmp_path: Path) -> None:
    refused(make_zip(tmp_path / "a.zip", {"..\\..\\evil": b"x"}), "outside its folder")


@pytest.mark.parametrize("target", ["/etc", "..", "../..", "a/../../x"])
def test_links_that_lead_out(tmp_path: Path, target: str) -> None:
    refused(
        make_tar(tmp_path / "a.tar.gz", (entry("link", tarfile.SYMTYPE, target), b"")),
        "leads out",
    )
    info = zipfile.ZipInfo("link")
    info.external_attr = (stat.S_IFLNK | 0o777) << 16
    with zipfile.ZipFile(tmp_path / "a.zip", "w") as out:
        out.writestr(info, target)
    refused(tmp_path / "a.zip", "leads out")


def test_links_that_lead_out_together(tmp_path: Path) -> None:
    """Each looks harmless by its text: "d/.." is "." until d leads to the top itself."""
    refused(
        make_tar(
            tmp_path / "a.tar.gz",
            (entry("d", tarfile.SYMTYPE, "."), b""),
            (entry("e", tarfile.SYMTYPE, "d/.."), b""),
        ),
        "leads out",
    )


def test_no_file_is_written_through_a_link(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    refused(
        make_tar(
            work / "a.tar.gz",
            (entry("d", tarfile.SYMTYPE, str(outside)), b""),
            (entry("d/evil"), b"x"),
        ),
        "leads out",
    )
    refused(
        make_tar(
            work / "b.tar.gz",
            (entry("d", tarfile.SYMTYPE, "../../outside"), b""),
            (entry("d/evil"), b"x"),
        ),
        "same name",
    )
    assert list(outside.iterdir()) == []


def test_no_link_is_made_through_a_link(tmp_path: Path) -> None:
    """It used to be refused only after the second link stood in the other folder."""
    outside = tmp_path / "autostart"
    outside.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    for name in ("d/evil.desktop", "d/new/evil"):
        refused(
            make_tar(
                work / "a.tar.gz",
                (entry("d", tarfile.SYMTYPE, "../../autostart"), b""),
                (entry(name, tarfile.SYMTYPE, "x"), b""),
            ),
            "inside a link",
        )
        assert list(outside.iterdir()) == []


@pytest.mark.parametrize("kind", [tarfile.XHDTYPE, tarfile.GNUTYPE_LONGNAME])
def test_a_header_that_would_fill_the_memory(tmp_path: Path, kind: bytes) -> None:
    refused(
        make_tar(tmp_path / "a.tar.gz", (entry("x", kind), b"0" * (HEADER_LIMIT + 1))),
        "too long a name",
    )


def test_hard_link_to_a_file_outside(tmp_path: Path) -> None:
    (tmp_path / "secret").write_text("secret")
    refused(
        make_tar(tmp_path / "a.tar.gz", (entry("x", tarfile.LNKTYPE, "../secret"), b"")),
        "outside its folder",
    )
    refused(
        make_tar(tmp_path / "b.tar.gz", (entry("x", tarfile.LNKTYPE, "nothing"), b"")),
        "it lacks",
    )


@pytest.mark.parametrize("kind", [tarfile.FIFOTYPE, tarfile.CHRTYPE, tarfile.BLKTYPE])
def test_special_files(tmp_path: Path, kind: bytes) -> None:
    refused(make_tar(tmp_path / "a.tar.gz", (entry("x", kind), b"")), "special file")


def test_same_name_twice(tmp_path: Path) -> None:
    refused(make_tar(tmp_path / "a.tar.gz", (entry("x"), b"1"), (entry("x"), b"2")), "same name")


def test_bombs(tmp_path: Path) -> None:
    zeros = bytes(4 * 1024 * 1024)
    limits = Limits(keep_free=0, free_growth=1024 * 1024, ratio=10)
    refused(make_zip(tmp_path / "a.zip", {"zeros": zeros}), "more than", limits)
    refused(make_tar(tmp_path / "a.tar.gz", (entry("zeros"), zeros)), "more than", limits)
    many = make_zip(tmp_path / "many.zip", {f"{n}": b"" for n in range(20)})
    refused(many, "more than 10 files", Limits(keep_free=0, files=10))


def test_a_size_that_lies(tmp_path: Path) -> None:
    """The header promises 1 byte. Whatever is written counts, and the archive is refused."""
    archive = make_zip(tmp_path / "a.zip", {"zeros": bytes(3 * 1024 * 1024)})
    data = archive.read_bytes()
    size = (3 * 1024 * 1024).to_bytes(4, "little")
    assert data.count(size) == 2
    archive.write_bytes(data.replace(size, (1).to_bytes(4, "little")))
    refused(archive, "damaged|more than", Limits(keep_free=0, free_growth=1024 * 1024, ratio=1))


def test_damaged_empty_and_unknown(tmp_path: Path) -> None:
    for name in ("a.zip", "a.tar.gz", "a.tar.xz"):
        (tmp_path / name).write_bytes(b"not an archive")
        refused(tmp_path / name, "damaged")
    whole = make_tar(tmp_path / "b.tar.gz", (entry("x"), os.urandom(200_000)))
    whole.write_bytes(whole.read_bytes()[:100_000])
    refused(whole, "damaged")
    refused(make_zip(tmp_path / "empty.zip", {}), "empty")
    (tmp_path / "a.txt").write_text("x")
    refused(tmp_path / "a.txt", "not an archive")


def test_password(tmp_path: Path) -> None:
    archive = make_zip(tmp_path / "a.zip", {"x": b"x"})
    data = bytearray(archive.read_bytes())
    data[6] |= 1  # The flag in the local header, then in the table of contents.
    data[data.index(b"PK\x01\x02") + 8] |= 1
    archive.write_bytes(data)
    refused(archive, "password")


def test_full_disk(tmp_path: Path) -> None:
    archive = make_zip(tmp_path / "a.zip", {"x": b"x"})
    refused(archive, "almost full", Limits(keep_free=1 << 62))


def test_stop(tmp_path: Path) -> None:
    archive = make_zip(tmp_path / "a.zip", {"x": b"x"})
    stop = threading.Event()
    stop.set()
    with pytest.raises(Stopped):
        extract(archive, SMALL, stop)
    assert [p.name for p in tmp_path.iterdir()] == ["a.zip"]


def test_started_names_the_hidden_folder(tmp_path: Path) -> None:
    seen: list[Path] = []
    extract(make_zip(tmp_path / "a.zip", {"x": b"x"}), SMALL, started=seen.append)
    assert seen[0].parent == tmp_path
    assert not seen[0].exists()


def test_missing_tool(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "tool", lambda *names: None)
    for name, needed in (("a.rar", "bsdtar"), ("a.7z", "bsdtar"), ("a.tar.zst", "zstd")):
        (tmp_path / name).write_bytes(b"x")
        refused(tmp_path / name, f"install {needed}")


@needs(shutil.which("zstd"), "zstd")
def test_zstd(tmp_path: Path) -> None:
    plain = make_tar(tmp_path / "a.tar", (entry("x"), b"data"), (entry("y"), b"more"), mode="w")
    subprocess.run(["zstd", "-q", "--rm", str(plain)], check=True)  # noqa: S603, S607
    assert (extract(tmp_path / "a.tar.zst", SMALL) / "x").read_bytes() == b"data"
    (tmp_path / "b.tar.zst").write_bytes(b"not zstd")
    refused(tmp_path / "b.tar.zst", "damaged")


def fake_bsdtar(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str) -> None:
    program = tmp_path / "bin" / "bsdtar"
    program.parent.mkdir()
    program.write_text(f"#!/bin/sh\n{script}\n")
    program.chmod(0o755)
    monkeypatch.setattr(module, "tool", lambda *names: str(program) if "bsdtar" in names else None)


def test_rar_through_bsdtar(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """What bsdtar writes is checked like any tar."""
    work = tmp_path / "work"
    work.mkdir()
    good = make_tar(tmp_path / "good.tar", (entry("x"), b"data"), (entry("y"), b""), mode="w")
    evil = make_tar(tmp_path / "evil.tar", (entry("../x"), b"data"), mode="w")
    fake_bsdtar(tmp_path, monkeypatch, f'case "$*" in *good.rar) cat {good};; *) cat {evil};; esac')
    for name in ("good.rar", "evil.rar"):
        (work / name).write_bytes(b"rar")
    assert (extract(work / "good.rar", SMALL) / "x").read_bytes() == b"data"
    refused(work / "evil.rar", "outside its folder")


def test_program_that_hangs_is_stopped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    work = tmp_path / "work"
    work.mkdir()
    (work / "a.rar").write_bytes(b"rar")
    fake_bsdtar(tmp_path, monkeypatch, "exec sleep 60")
    refused(work / "a.rar", "too long", Limits(keep_free=0, seconds=1))


def seven(archive: Path, folder: Path, *options: str) -> Path:
    assert SEVEN is not None
    command = [SEVEN, "a", "-bd", *options, str(archive), "."]
    subprocess.run(command, cwd=folder, check=True, stdout=subprocess.DEVNULL)  # noqa: S603
    return archive


@needs_seven
def test_seven(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "tool", lambda *names: SEVEN if "7z" in names else None)
    source = tmp_path / "source"
    (source / "sub").mkdir(parents=True)
    (source / "a.txt").write_bytes(b"one")
    (source / "sub/صورة.txt").write_bytes(b"two")
    work = tmp_path / "work"
    work.mkdir()
    folder = extract(seven(work / "files.7z", source), SMALL)
    assert (folder / "a.txt").read_bytes() == b"one"
    assert (folder / "sub/صورة.txt").read_bytes() == b"two"

    refused(seven(work / "locked.7z", source, "-psecret"), "password")
    refused(seven(work / "hidden.7z", source, "-psecret", "-mhe=on"), "password")
    (source / "zeros").write_bytes(bytes(4 * 1024 * 1024))
    bomb = seven(work / "bomb.7z", source)
    refused(bomb, "more than", Limits(keep_free=0, free_growth=1024 * 1024, ratio=1))
    (source / "link").symlink_to("/etc")
    refused(seven(work / "links.7z", source, "-snl"), "links")
    (work / "broken.7z").write_bytes(b"not an archive")
    refused(work / "broken.7z", "damaged")


@needs_seven
@needs(shutil.which("bsdtar"), "bsdtar")
def test_seven_through_the_real_bsdtar(tmp_path: Path) -> None:
    source, work = tmp_path / "source", tmp_path / "work"
    (source / "sub").mkdir(parents=True)
    work.mkdir()
    (source / "a.txt").write_bytes(b"one")
    (source / "sub/صورة.txt").write_bytes(b"two")
    folder = extract(seven(work / "files.7z", source), SMALL)
    assert (folder / "a.txt").read_bytes() == b"one"
    assert (folder / "sub/صورة.txt").read_bytes() == b"two"
    for name, options in (("locked.7z", ["-psecret"]), ("hidden.7z", ["-psecret", "-mhe=on"])):
        refused(seven(work / name, source, *options), "password")
    (source / "link").symlink_to("/etc")
    refused(seven(work / "links.7z", source, "-snl"), "leads out")
    (work / "broken.7z").write_bytes(b"not an archive")
    refused(work / "broken.7z", "damaged")
