package io.github.mohammed_w_mosabeh.sayl.helper.core

import org.json.JSONObject
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayOutputStream
import java.io.EOFException

class FramesAndMessagesTest {
    private fun incoming(text: String) = Incoming.parse(text.encodeToByteArray())

    @Test
    fun `a frame is a length, a kind and the bytes`() {
        val out = ByteArrayOutputStream()
        Frames.write(out, "hi".encodeToByteArray())
        assertArrayEquals(byteArrayOf(0, 0, 0, 2, 0, 'h'.code.toByte(), 'i'.code.toByte()), out.toByteArray())
        assertEquals("hi", Frames.read(out.toByteArray().inputStream()).decodeToString())
    }

    @Test
    fun `a frame that lies is refused before memory is set aside`() {
        fun read(vararg bytes: Int) = Frames.read(ByteArray(bytes.size) { bytes[it].toByte() }.inputStream())
        assertThrows(ProtocolException::class.java) { read(0x7f, 0xff, 0xff, 0xff, 0) }
        assertThrows(ProtocolException::class.java) { read(0xff, 0xff, 0xff, 0xff, 0) }
        assertThrows(ProtocolException::class.java) { read(0, 0, 0, 1, 9, 0) }
        assertThrows(EOFException::class.java) { read(0, 0, 0, 5, 0, 1) }
        assertThrows(ProtocolException::class.java) { Frames.write(ByteArrayOutputStream(), ByteArray((1 shl 20) + 1)) }
    }

    @Test
    fun `reads what the computer says`() {
        assertEquals(
            Incoming.Welcome("PC", listOf("192.168.1.5"), 6973, true),
            incoming("""{"type":"welcome","v":1,"name":"PC","addresses":["192.168.1.5","8.8.8.8"],"port":6973,"auto_start":true}"""),
        )
        assertEquals(
            Incoming.Added(listOf(Answer("id", "refused", "", "scheme"))),
            incoming("""{"type":"added","links":[{"id":"id","status":"refused","reason":"scheme"}]}"""),
        )
        assertEquals(Incoming.Error("too_fast"), incoming("""{"type":"error","code":"too_fast"}"""))
        assertEquals(Incoming.Pong, incoming("""{"type":"pong"}"""))
        val queue = incoming("""{"type":"queue","downloads":[{"id":"d","name":"n","status":"active","total":null,"done":5,"mine":true}, 3]}""")
        val row = (queue as Incoming.Queue).downloads.single()
        assertEquals(Download("d", "n", "active", 0, 5, 0, true, ""), row)
        assertTrue(row.canPause && !row.canResume && !row.finished)
    }

    @Test
    fun `survives nonsense`() {
        assertNull(incoming("""{"type":"from the future"}"""))
        assertNull(incoming("{}"))
        assertEquals(Incoming.Queue(emptyList()), incoming("""{"type":"queue","downloads":"x"}"""))
        listOf("", "[]", "nonsense", "{").forEach { text ->
            assertThrows(text, ProtocolException::class.java) { incoming(text) }
        }
    }

    @Test
    fun `says what the protocol wants`() {
        val add = JSONObject(Outgoing.add(listOf(SharedLink("i", "https://a.example/\"x"))).decodeToString())
        assertEquals("https://a.example/\"x", add.getJSONArray("links").getJSONObject(0).getString("url"))
        val pair = JSONObject(Outgoing.pair("c", "n", "Y2VydA==").decodeToString())
        assertEquals(setOf("type", "v", "code", "name", "certificate"), pair.keys().asSequence().toSet())
        assertEquals("d", JSONObject(Outgoing.pause("d").decodeToString()).getString("download"))
    }
}
