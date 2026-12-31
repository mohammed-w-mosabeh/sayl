package io.github.mohammed_w_mosabeh.sayl.helper.core

import com.sun.net.httpserver.HttpExchange
import com.sun.net.httpserver.HttpServer
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.ClassRule
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.net.HttpURLConnection
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.URI
import java.time.LocalDate
import java.util.concurrent.Executors
import kotlin.random.Random

class LendingTest {
    @get:Rule
    val folder = TemporaryFolder()
    private val scope = CoroutineScope(Dispatchers.Default)
    private val content = Random(1).nextBytes(500_000)
    private val asked = mutableListOf<Map<String, List<String>>>()
    private lateinit var website: HttpServer
    private lateinit var computer: FakeComputer
    private lateinit var limits: LendStore
    private lateinit var client: LinkClient
    private val phone = Phone()

    /** Mobile data that is this computer's own network, in a state the test chooses. */
    private inner class Phone : MobileData {
        @Volatile
        var now = Conditions(available = true, battery = 80)

        override fun conditions() = now

        // The test's website is on this machine, which a real request may not name.
        override fun open(url: String) =
            URI(url.replace("site.example", "127.0.0.1:${website.address.port}")).toURL().openConnection() as HttpURLConnection
    }

    @Before
    fun start() {
        website = HttpServer.create(InetSocketAddress(InetAddress.getLoopbackAddress(), 0), 0)
        website.executor = Executors.newCachedThreadPool()
        website.createContext("/file") { exchange ->
            synchronized(asked) { asked.add(exchange.requestHeaders.toMap()) }
            send(exchange, 206, content)
        }
        website.createContext("/moved") { exchange ->
            exchange.responseHeaders.add("Location", "http://site.example/file")
            send(exchange, 302, ByteArray(0))
        }
        website.createContext("/gone") { send(it, 410, "used".encodeToByteArray()) }
        website.start()
        computer = FakeComputer(computerKey, phoneKey.certificate)
        limits = LendStore(File(folder.root, "lending.json"))
        val store = Store(File(folder.root, "link.json"))
        store.pair(Computer(computerKey.pin, "PC", computer.port, listOf("127.0.0.1")))
        val surroundings = object : Surroundings {
            override val deviceName = "Pixel"
            override fun identity() = phoneKey.identity
        }
        client = LinkClient(store, surroundings, Lender(limits, phone))
    }

    @After
    fun stop() {
        scope.cancel()
        computer.close()
        website.stop(0)
    }

    private fun send(exchange: HttpExchange, status: Int, body: ByteArray) {
        exchange.responseHeaders.add("ETag", "\"v1\"")
        exchange.sendResponseHeaders(status, if (body.isEmpty()) -1 else body.size.toLong())
        runCatching { exchange.responseBody.use { it.write(body) } }
    }

    /** Connected and lending, with a computer that asks for `url` on the first line it gets. */
    private fun lend(url: String, settings: LendSettings = LendSettings(on = true)) {
        val plain = computer.answer
        computer.answer = { message ->
            if (message.getString("type") == "line") {
                JSONObject().put("type", "get").put("url", url)
                    .put("headers", JSONObject().put("Cookie", "k=v").put("Range", "bytes=0-"))
            } else {
                plain(message)
            }
        }
        runBlocking { client.lend(settings) }
        scope.launch { client.stayConnected() }
        runBlocking { withTimeout(10_000) { client.state.first { it.status == Status.ONLINE } } }
    }

    private fun ask() = computer.push(JSONObject().put("type", "lines").put("count", 1))

    @Test
    fun `fetches a file for the computer`() {
        lend("http://site.example/file")
        assertEquals("ok", computer.next("source").getString("state"))
        ask()
        val reply = computer.next("reply")
        assertEquals(206, reply.getInt("status"))
        val headers = reply.getJSONObject("headers")
        assertEquals("\"v1\"", headers.keys().asSequence().first { it.equals("etag", true) }.let(headers::getString))
        computer.next("end")
        assertArrayEquals(content, computer.files.toByteArray())
        val sent = synchronized(asked) { asked.single() }
        assertEquals(listOf("k=v"), sent["Cookie"])
        assertEquals(listOf("bytes=0-"), sent["Range"])
        assertEquals(listOf("identity"), sent["Accept-encoding"])
        assertTrue(limits.usedToday >= content.size)
    }

    @Test
    fun `leaves redirects and errors to the computer`() {
        lend("http://site.example/moved")
        ask()
        val moved = computer.next("reply")
        assertEquals(302, moved.getInt("status"))
        computer.next("end")
        assertTrue("it followed", synchronized(asked) { asked.isEmpty() })
    }

    @Test
    fun `passes an error page on`() {
        lend("http://site.example/gone")
        ask()
        assertEquals(410, computer.next("reply").getInt("status"))
        computer.next("end")
        assertEquals("used", computer.files.toByteArray().decodeToString())
    }

    @Test
    fun `stops at its own limit, in the middle too`() {
        lend("http://site.example/file", LendSettings(on = true, daily = 200_000))
        ask()
        computer.next("reply")
        assertEquals("quota", computer.next("failed").getString("code"))
        assertTrue(computer.files.size() <= 200_000)
    }

    @Test
    fun `refuses while the battery is low, and says so by itself`() {
        lend("http://site.example/file")
        assertEquals("ok", computer.next("source").getString("state"))
        phone.now = phone.now.copy(battery = 19)
        client.lendingMoved()
        assertEquals("battery", computer.next("source").getString("state"))
        ask()
        assertEquals("battery", computer.next("failed").getString("code"))
        assertEquals(0, computer.files.size())
    }

    @Test
    fun `a line ends with the connection that asked for it`() {
        lend("http://site.example/file")
        ask()
        computer.next("end")
        computer.answer = { null }
        computer.hangUp()
        computer.heard.clear()
        assertEquals("hello", checkNotNull(computer.next("hello")).getString("type"))
    }

    @Test
    fun `each reason not to lend, the most telling first`() {
        val good = Conditions(available = true, battery = 80)
        val lender = Lender(limits, phone)
        fun state(conditions: Conditions, settings: LendSettings = LendSettings(on = true)): String {
            limits.settings = settings
            phone.now = conditions
            return lender.status().state
        }
        assertEquals("off", state(good, LendSettings()))
        assertEquals("no_network", state(good.copy(available = false)))
        assertEquals("roaming", state(good.copy(roaming = true)))
        assertEquals("ok", state(good.copy(roaming = true), LendSettings(on = true, roaming = true)))
        assertEquals("saver", state(good.copy(saver = true)))
        assertEquals("battery", state(good.copy(battery = 19)))
        assertEquals("ok", state(good.copy(battery = 19, charging = true)))
        assertEquals("ok", state(good.copy(battery = 20)))
        assertEquals("hot", state(good.copy(hot = true)))
        assertEquals("quota", state(good, LendSettings(on = true, daily = 0)))
        assertEquals("ok", state(good))
    }

    @Test
    fun `the lower limit counts, and both start again in time`() {
        var today = LocalDate.of(2026, 12, 30)
        val file = File(folder.root, "own.json")
        val store = LendStore(file) { today }
        store.settings = LendSettings(on = true, monthly = 3000, daily = 2000)
        store.charge(1000)
        assertEquals(960L, store.left)
        today = today.plusDays(1)
        assertEquals("the month is the lower one now", 1960L, store.left)
        store.save()
        assertEquals(1960L, LendStore(file) { today }.left)
        today = today.plusDays(1)
        assertEquals(2000L, store.left)
    }

    @Test
    fun `a broken file means nothing is lent`() {
        val file = File(folder.root, "own.json").apply { writeText("{\"on\": tr") }
        assertFalse(LendStore(file).settings.on)
    }

    @Test
    fun `only websites, and nothing on the phone itself`() {
        listOf("http://a.example/x", "https://192.0.2.1:8443/x?y=1").forEach { assertTrue(it, Lender.mayFetch(it)) }
        listOf(
            "ftp://a.example/x", "file:///sdcard/x", "content://x/y", "http://localhost/x", "http://127.0.0.1:8080/",
            "http://[::1]/", "http://[::ffff:127.0.0.1]/", "http://x.localhost./", "http://0.0.0.0/", "nonsense", "http://",
        ).forEach { assertFalse(it, Lender.mayFetch(it)) }
    }

    companion object {
        @get:ClassRule
        @JvmStatic
        val keys = TemporaryFolder()
        private val computerKey by lazy { TestKey(keys.root, "computer") }
        private val phoneKey by lazy { TestKey(keys.root, "phone") }
    }
}
