package io.github.mohammed_w_mosabeh.sayl.helper.core

import org.junit.Assert.assertEquals
import org.junit.Test

class LinksTest {
    private fun check(text: String, vararg links: String) = assertEquals(text, links.toList(), linksIn(text))

    @Test
    fun `finds links among words`() {
        check("https://example.org/a.iso", "https://example.org/a.iso")
        check("Watch \"this\" https://example.org/v?id=1&t=2 now!", "https://example.org/v?id=1&t=2")
        check("HTTP://EXAMPLE.org/A", "HTTP://EXAMPLE.org/A")
        check("one https://a.example/1\ntwo https://a.example/2 https://a.example/1", "https://a.example/1", "https://a.example/2")
        check("magnet:?xt=urn:btih:abc&dn=x", "magnet:?xt=urn:btih:abc&dn=x")
    }

    @Test
    fun `leaves the sentence's punctuation out`() {
        check("(see https://a.example/x).", "https://a.example/x")
        check("https://a.example/Foo_(bar)", "https://a.example/Foo_(bar)")
        check("https://a.example/[1]", "https://a.example/[1]")
        check("شاهد https://a.example/x، ثم https://a.example/y؟", "https://a.example/x", "https://a.example/y")
        check("<https://a.example/x>", "https://a.example/x")
    }

    @Test
    fun `takes nothing else`() {
        check("no link")
        check("ftp://a.example/x file:///etc/passwd javascript:alert(1) https:// xhttps")
        check("https://a.example/" + "x".repeat(5000))
        assertEquals(MAX_LINKS, linksIn((1..150).joinToString(" ") { "https://a.example/$it" }).size)
    }
}
