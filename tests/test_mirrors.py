"""Metalinks and Link headers, honest and hostile."""

import hashlib
import time

import pytest

from daemon.swarm import mirrors
from daemon.swarm.mirrors import (
    MetalinkError,
    about,
    allowed,
    from_headers,
    from_list,
    parse,
    project_list,
)

HOME = "https://files.example.org/pub/a.iso"
SHA = hashlib.sha256(b"a").hexdigest()
SHA5 = hashlib.sha512(b"a").hexdigest()


def meta4(inside: str, name: str = "a.iso") -> bytes:
    space = "urn:ietf:params:xml:ns:metalink"
    return f'<metalink xmlns="{space}"><file name="{name}">{inside}</file></metalink>'.encode()


def test_version_4() -> None:
    [found] = parse(
        meta4(
            f"""<size>5</size><hash type="md5">{"0" * 32}</hash>
            <hash type="sha-256">{SHA}</hash><hash type="sha-512">{SHA5}</hash>
            <pieces length="2" type="sha-256">{f"<hash>{SHA}</hash>" * 3}</pieces>
            <url priority="2" location="DE">http://two.example/a.iso</url>
            <url priority="1"> https://one.example/a.iso </url>
            <url priority="1">ftp://three.example/a.iso</url>
            <url>https://last.example/a.iso</url><url priority="7">http://two.example/a.iso</url>"""
        ),
        HOME,
    )
    assert (found.name, found.size, found.checksum) == ("a.iso", 5, f"sha512:{SHA5}")
    assert found.pieces == mirrors.Pieces("sha256", 2, (SHA,) * 3)
    assert [(m.url, m.priority, m.country) for m in found.mirrors] == [
        ("https://one.example/a.iso", 1, ""),
        ("http://two.example/a.iso", 2, "de"),
        ("https://last.example/a.iso", mirrors.LAST, ""),
    ]


def test_version_3() -> None:
    [found] = parse(
        f"""<?xml version="1.0"?><metalink version="3.0" xmlns="http://www.metalinker.org/"><files>
        <file name="a.iso"><size>5</size>
        <verification><hash type="sha256">{SHA}</hash></verification>
        <resources><url type="http" preference="10">http://slow.example/a.iso</url>
        <url type="http" preference="100" location="fr">http://fast.example/a.iso</url>
        <url type="bittorrent">http://t.example/a.torrent</url></resources>
        </file></files></metalink>""".encode(),
        HOME,
    )
    assert found.checksum == f"sha256:{SHA}"
    assert [m.url for m in found.mirrors][:2] == [
        "http://fast.example/a.iso",
        "http://slow.example/a.iso",
    ]
    assert "http://t.example/a.torrent" not in [m.url for m in found.mirrors]


@pytest.mark.parametrize(
    ("data", "why"),
    [
        (b'<!DOCTYPE a [<!ENTITY b "c">]><metalink/>', "DTD"),
        ('<!DOCTYPE a [<!ENTITY b "c">]><metalink/>'.encode("utf-16"), "DTD"),
        (b"<html></html>", "not a metalink"),
        (b"<metalink", "damaged"),
        (b"", "damaged"),
        (b'<?xml version="1.0" encoding="nonsense"?><metalink/>', "damaged"),
        (b" " * (mirrors.MAX_METALINK + 1), "too large"),
    ],
)
def test_what_is_refused(data: bytes, why: str) -> None:
    with pytest.raises(MetalinkError, match=why):
        parse(data, HOME)


@pytest.mark.parametrize(
    "pieces",
    [
        f'<pieces length="2" type="sha-256"><hash>{SHA}</hash></pieces>',  # Too few.
        f'<pieces length="0" type="sha-256"><hash>{SHA}</hash></pieces>',
        f'<pieces length="5" type="sha-1"><hash>{"0" * 40}</hash></pieces>',  # Proves nothing.
        '<pieces length="5" type="sha-256"><hash>x</hash></pieces>',
    ],
)
def test_pieces_that_do_not_fit_are_ignored(pieces: str) -> None:
    [found] = parse(meta4(f"<size>5</size>{pieces}"), HOME)
    assert found.pieces is None


def test_weak_or_broken_hashes_and_sizes_do_not_count() -> None:
    [found] = parse(
        meta4(f'<size>-5</size><hash type="sha-1">{"0" * 40}</hash><hash>zz</hash>'), HOME
    )
    assert (found.size, found.checksum) == (0, "")


def test_not_more_than_a_hundred() -> None:
    links = "".join(f"<url>https://m{n}.example/a</url>" for n in range(500))
    [found] = parse(meta4(links), HOME)
    assert len(found.mirrors) == mirrors.MAX_MIRRORS


@pytest.mark.parametrize(
    ("url", "good"),
    [
        ("https://m.example/a", True),
        ("http://93.184.216.34/a", True),
        ("http://127.0.0.1:6880/a", False),
        ("http://192.168.1.1/a", False),
        ("http://[::1]/a", False),
        ("http://[fe80::1%25eth0]/a", False),
        ("http://169.254.169.254/latest", False),
        ("http://localhost/a", False),
        ("http://router/a", False),
        ("http://nas.local/a", False),
        ("https://user:pw@m.example/a", False),
        ("https://m.example:99999/a", False),
        ("https://m.example/a\r\nX: y", False),
        ("ftp://m.example/a", False),
        ("file:///etc/passwd", False),
        ("https:///a", False),
        ("http://[broken/a", False),
    ],
)
def test_where_a_mirror_may_be(url: str, good: bool) -> None:
    assert allowed(url, HOME) is good


def test_a_server_at_home_may_name_its_neighbour() -> None:
    assert allowed("http://192.168.1.3/a", "http://192.168.1.2/a")


def test_link_headers() -> None:
    found = from_headers(
        {
            "link": "<https://b.example/a.iso>; rel=duplicate; pri=2; geo=DE, "
            '</m/a.iso>; pri=1; rel="duplicate", <http://10.0.0.1/a>; rel=duplicate, '
            '<a.iso.meta4>; rel=describedby; type="application/metalink4+xml", '
            '<a.iso.asc>; rel=describedby; type="application/pgp-signature", '
            '<https://x.example/>; rel="next"; title="a, <b>; rel=duplicate"',
        },
        HOME,
    )
    assert [(m.url, m.country) for m in found.mirrors] == [
        ("https://files.example.org/m/a.iso", ""),
        ("https://b.example/a.iso", "de"),
    ]
    assert found.metalinks == ("https://files.example.org/pub/a.iso.meta4",)
    assert from_headers({}, HOME) == mirrors.Listing()


def test_the_entry_for_one_file() -> None:
    found = parse(meta4("<size>5</size>", "dir/a%20b.iso"), HOME)
    assert about(found, "a b.iso", 5) is found[0]
    assert about(found, "a b.iso", 6) is None  # Another version of it.
    assert about(found, "c.iso", 5) is None


@pytest.mark.parametrize("text", ["<", "<a>;", "<a>; a=", '<a>; a="', "<a>; ", "<a> ;a", " "])
def test_a_hostile_header_costs_no_time(text: str) -> None:
    began = time.perf_counter()
    from_headers({"link": text * 40_000}, HOME)
    assert time.perf_counter() - began < 2


def test_the_list_of_arch_linux() -> None:
    link = "https://mirror.example/archlinux/iso/2026.12.01/archlinux-2026.12.01-x86_64.iso"
    found = project_list(link)
    assert found is not None
    assert found[1] == "iso/2026.12.01/archlinux-2026.12.01-x86_64.iso"
    listed = (
        b"## Germany\n#Server = https://one.example/archlinux/$repo/os/$arch\n"
        b"Server = https://two.example/$repo/os/$arch\n"
        b"#Server = http://plain.example/$repo/os/$arch\n"
        b"#Server = https://127.0.0.1/$repo/os/$arch\n"
        b"#Server = https://odd.example/arch\n"
    )
    assert [one.url for one in from_list(listed, found[1], link)] == [
        f"https://one.example/archlinux/{found[1]}",
        f"https://two.example/{found[1]}",
    ]
    assert project_list("https://a.example/iso/ubuntu.iso") is None
