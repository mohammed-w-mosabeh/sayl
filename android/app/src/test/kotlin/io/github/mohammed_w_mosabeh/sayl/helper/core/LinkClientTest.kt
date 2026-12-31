package io.github.mohammed_w_mosabeh.sayl.helper.core

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.json.JSONArray
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.ClassRule
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

class LinkClientTest {
    @get:Rule
    val folder = TemporaryFolder()
    private val finished = LinkedBlockingQueue<Download>()
    private val scope = CoroutineScope(Dispatchers.Default)
    private val phone = object : Surroundings {
        override val deviceName = "Pixel"
        override fun identity() = phoneKey.identity
        override fun finished(download: Download) {
            finished.add(download)
        }
    }
    private lateinit var computer: FakeComputer
    private lateinit var store: Store
    private lateinit var client: LinkClient

    @Before
    fun start() {
        computer = FakeComputer(computerKey, phoneKey.certificate)
        store = Store(File(folder.root, "link.json"))
        client = LinkClient(store, phone, Lender(LendStore(File(folder.root, "lending.json")), object : MobileData {}))
    }

    @After
    fun stop() {
        scope.cancel()
        computer.close()
    }

    private fun paired(pin: String = computerKey.pin) = store.pair(Computer(pin, "PC", computer.port, listOf("127.0.0.1")))

    private fun connect() {
        scope.launch { client.stayConnected() }
    }

    private fun until(what: (LinkState) -> Boolean): LinkState =
        runBlocking { withTimeout(10_000) { client.state.first(what) } }

    private fun offer(pin: String = computerKey.pin) =
        PairingLink(pin, "the-code", computer.port, listOf("127.0.0.1"), "PC")

    @Test
    fun `pairs without showing a key first`() {
        computer.answer = {
            if (it.getString("type") == "pair") JSONObject().put("type", "paired").put("v", 1).put("name", "Laptop") else null
        }
        runBlocking { client.pair(offer()) }
        val message = computer.next("pair")
        assertEquals("the-code", message.getString("code"))
        assertEquals("Pixel", message.getString("name"))
        assertEquals("Laptop", store.computer?.name)
        assertEquals(Status.OFFLINE, client.state.value.status)
    }

    @Test
    fun `tells a refused code from another computer`() {
        computer.answer = { JSONObject().put("type", "error").put("code", "pairing_refused") }
        val refused = assertThrows(PairingException::class.java) { runBlocking { client.pair(offer()) } }
        assertEquals("pairing_refused", refused.code)
        computer.heard.clear()
        assertThrows(WrongComputerException::class.java) { runBlocking { client.pair(offer(phoneKey.pin)) } }
        assertTrue("the code went to a stranger", computer.heard.isEmpty())
        assertEquals(null, store.computer)
    }

    @Test
    fun `delivers what waited, once connected`() {
        paired()
        runBlocking { assertEquals(2, client.share(listOf("https://a.example/1", "https://a.example/2"))) }
        assertTrue(client.hasWork())
        connect()
        assertEquals(2, computer.next("add").getJSONArray("links").length())
        until { state -> state.status == Status.ONLINE && state.autoStart && state.links.all { it.status == "waiting" } }
        assertFalse(client.hasWork())
        // The answer given on the computer arrives by itself.
        val link = store.links.first()
        computer.push(
            JSONObject().put("type", "added").put(
                "links",
                JSONArray(listOf(JSONObject().put("id", link.id).put("status", "added").put("download", "d1"))),
            ),
        )
        until { state -> state.links.any { it.download == "d1" } }
    }

    @Test
    fun `sends at once when connected, and controls downloads`() {
        paired()
        connect()
        until { it.status == Status.ONLINE }
        runBlocking {
            client.share(listOf("https://a.example/1"))
            assertEquals(1, computer.next("add").getJSONArray("links").length())
            assertTrue(client.pause("d1"))
            assertEquals("d1", computer.next("pause").getString("download"))
            assertTrue(client.resume("d1"))
            assertEquals("d1", computer.next("resume").getString("download"))
        }
    }

    @Test
    fun `says once that a download ended`() {
        paired()
        connect()
        until { it.status == Status.ONLINE }
        fun queue(status: String) = JSONObject().put("type", "queue").put(
            "downloads",
            JSONArray(listOf(JSONObject().put("id", "d1").put("name", "a.iso").put("status", status).put("mine", true))),
        )
        computer.push(queue("active"))
        until { it.downloads.singleOrNull()?.status == "active" }
        assertTrue(client.hasWork())
        computer.push(queue("completed"))
        computer.push(queue("completed"))
        assertEquals("a.iso", finished.poll(10, TimeUnit.SECONDS)?.name)
        until { it.downloads.singleOrNull()?.status == "completed" }
        assertEquals(null, finished.poll(300, TimeUnit.MILLISECONDS))
        assertFalse(client.hasWork())
    }

    @Test
    fun `comes back after the line breaks`() {
        paired()
        connect()
        until { it.status == Status.ONLINE }
        computer.next("hello")
        computer.hangUp()
        computer.next("hello")
        until { it.status == Status.ONLINE }
    }

    @Test
    fun `stops when the computer removed this phone`() {
        computer.trusted = null
        paired()
        connect()
        until { it.status == Status.REMOVED }
        computer.trusted = phoneKey.certificate
        computer.answer = { if (it.getString("type") == "pair") JSONObject().put("type", "paired").put("name", "PC") else computer.welcome() }
        runBlocking { client.pair(offer()) }
        until { it.status == Status.ONLINE }
    }

    @Test
    fun `keeps saying so when the computer then goes away`() {
        paired()
        client.nudge() // Left over from pairing.
        connect()
        until { it.status == Status.ONLINE }
        computer.push(JSONObject().put("type", "error").put("code", "not_paired"))
        until { it.status == Status.REMOVED }
        computer.close()
        client.nudge() // Someone opens the app.
        Thread.sleep(500) // The attempt itself is too short to be seen reliably.
        assertEquals(Status.REMOVED, client.state.value.status)
    }

    @Test
    fun `never talks to a computer with another key`() {
        paired(phoneKey.pin)
        connect()
        runBlocking { client.share(listOf("https://a.example/secret")) }
        assertEquals(null, computer.heard.poll(1500, TimeUnit.MILLISECONDS))
        assertEquals(1, store.pending.size)
    }

    @Test
    fun `unpairing hangs up and forgets`() {
        paired()
        connect()
        until { it.status == Status.ONLINE }
        runBlocking { client.unpair() }
        until { it.status == Status.UNPAIRED && it.computer.isEmpty() }
        assertEquals(null, store.computer)
    }

    companion object {
        @ClassRule
        @JvmField
        val keys = TemporaryFolder()
        private val computerKey by lazy { TestKey(keys.root, "computer") }
        private val phoneKey by lazy { TestKey(keys.root, "phone") }
    }
}
