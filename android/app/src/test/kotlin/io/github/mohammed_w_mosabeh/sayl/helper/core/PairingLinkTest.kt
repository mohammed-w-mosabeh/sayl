package io.github.mohammed_w_mosabeh.sayl.helper.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class PairingLinkTest {
    private val pin = "A".repeat(43)

    private fun uri(
        v: String = "1",
        k: String = pin,
        c: String = "code-code-code",
        p: String = "6973",
        a: String = "192.168.1.5,fd00%3A%3A5",
        n: String = "My%20laptop",
    ) = "sayl://pair?v=$v&k=$k&c=$c&p=$p&a=$a&n=$n"

    @Test
    fun `reads everything Sayl puts in the code`() {
        assertEquals(
            PairingLink(pin, "code-code-code", 6973, listOf("192.168.1.5", "fd00::5"), "My laptop"),
            PairingLink.parse(uri()),
        )
    }

    @Test
    fun `refuses anything else`() {
        val wrong = listOf(
            "", "hello", "https://example.org/?v=1", uri().replace("sayl://pair", "sayl://other"),
            uri(v = "2"), uri(k = "short"), uri(k = "$pin="), uri(c = ""), uri(c = "a b"), uri(p = "0"),
            uri(p = "70000"), uri(p = "x"), uri(a = ""), uri(a = "8.8.8.8"), uri(a = "evil.example"),
            uri(n = "%zz"), uri(n = "a".repeat(2000)),
        )
        wrong.forEach { assertNull(it, PairingLink.parse(it)) }
    }

    @Test
    fun `keeps only addresses on a local network`() {
        assertEquals(listOf("10.0.0.2"), PairingLink.parse(uri(a = "8.8.8.8,10.0.0.2,127.0.0.1"))?.addresses)
        listOf("10.1.2.3", "172.16.0.1", "172.31.9.9", "192.168.0.1", "fd12:3456::1", "FC00::1")
            .forEach { assertTrue(it, isLanAddress(it)) }
        listOf("172.32.0.1", "127.0.0.1", "::1", "2001:db8::1", "192.168.1", "192.168.1.256", "192.168.01.1", "fd00::1%wlan0", "x")
            .forEach { assertFalse(it, isLanAddress(it)) }
    }

    @Test
    fun `cleans names that try to look like something else`() {
        assertEquals("abc", cleanName(" a\u202eb\nc "))
        assertEquals("Sayl", cleanName("\u200f"))
        assertEquals(60, cleanName("x".repeat(99)).length)
    }
}
