package io.github.mohammed_w_mosabeh.sayl.helper.core

import org.json.JSONException
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URI
import java.net.URISyntaxException
import java.time.LocalDate
import kotlin.math.ceil

private const val MB = 1024L * 1024

/** What the person allows. Nothing is lent until they switch it on. */
data class LendSettings(
    val on: Boolean = false,
    val monthly: Long = 1024 * MB,
    val daily: Long = 200 * MB,
    val roaming: Boolean = false,
)

/** The phone's state, as far as it decides about lending. */
data class Conditions(
    val available: Boolean = false,
    val roaming: Boolean = false,
    val saver: Boolean = false,
    val battery: Int? = null,
    val charging: Boolean = false,
    val hot: Boolean = false,
)

/** `state` is "ok" or a short code from docs/PHONE_PROTOCOL.md. */
data class LendStatus(
    val state: String = "off",
    val conditions: Conditions = Conditions(),
    val left: Long = 0,
    val usedToday: Long = 0,
    val usedThisMonth: Long = 0,
    val settings: LendSettings = LendSettings(),
)

/** The way out over mobile data, and never over Wi-Fi. A test passes its own. */
interface MobileData {
    fun conditions(): Conditions = Conditions()

    /** Lending was switched on or off: ask Android for the mobile network, or let it go. */
    fun want(on: Boolean) = Unit

    /** Something is being fetched: the phone must not fall asleep over it. */
    fun busy(on: Boolean) = Unit

    /** Not connected yet. Throws IOException when there is no mobile data. */
    fun open(url: String): HttpURLConnection = throw IOException("no mobile data")
}

/** The limits and what was used of them, in a file of their own. Safe across threads. */
class LendStore(private val file: File, private val today: () -> LocalDate = LocalDate::now) {
    private var settingsNow = LendSettings()
    private var day = ""
    private var month = ""
    private var dayUsed = 0L
    private var monthUsed = 0L
    private var unsaved = 0L

    init {
        read()
    }

    @get:Synchronized
    @set:Synchronized
    var settings: LendSettings
        get() = settingsNow
        set(value) {
            settingsNow = value.copy(monthly = value.monthly.coerceIn(0, MAX), daily = value.daily.coerceIn(0, MAX))
            write()
        }

    @get:Synchronized
    val usedToday: Long
        get() {
            roll()
            return dayUsed
        }

    @get:Synchronized
    val usedThisMonth: Long
        get() {
            roll()
            return monthUsed
        }

    /** Both limits count, so the lower one decides. */
    @get:Synchronized
    val left: Long
        get() {
            roll()
            return minOf(settingsNow.monthly - monthUsed, settingsNow.daily - dayUsed).coerceAtLeast(0)
        }

    /** Counted with the packet headers, as the provider does. */
    @Synchronized
    fun charge(bytes: Int) {
        roll()
        val cost = ceil(bytes * OVERHEAD).toLong()
        dayUsed += cost
        monthUsed += cost
        unsaved += cost
        if (unsaved >= SAVE_EVERY) write()
    }

    @Synchronized
    fun save() {
        if (unsaved > 0) write()
    }

    private fun roll() {
        val now = today()
        if (day != now.toString()) {
            day = now.toString()
            dayUsed = 0
        }
        val thisMonth = "${now.year}-${now.monthValue}"
        if (month != thisMonth) {
            month = thisMonth
            monthUsed = 0
        }
    }

    private fun read() {
        val json = try {
            JSONObject(file.readText())
        } catch (_: IOException) {
            return // The first start.
        } catch (_: JSONException) {
            return // Broken: lending is then off, which is the safe side.
        }
        settingsNow = LendSettings(
            json.optBoolean("on"),
            json.optLong("monthly").coerceIn(0, MAX),
            json.optLong("daily").coerceIn(0, MAX),
            json.optBoolean("roaming"),
        )
        day = json.optString("day")
        month = json.optString("month")
        dayUsed = json.optLong("day_used").coerceAtLeast(0)
        monthUsed = json.optLong("month_used").coerceAtLeast(0)
    }

    private fun write() {
        val json = JSONObject()
            .put("on", settingsNow.on).put("monthly", settingsNow.monthly).put("daily", settingsNow.daily)
            .put("roaming", settingsNow.roaming).put("day", day).put("month", month)
            .put("day_used", dayUsed).put("month_used", monthUsed)
        val next = File(file.path + ".new")
        next.writeText(json.toString())
        if (!next.renameTo(file)) throw IOException("cannot replace ${file.name}")
        unsaved = 0
    }

    private companion object {
        const val OVERHEAD = 1.04
        const val SAVE_EVERY = MB
        const val MAX = 1L shl 50
    }
}

/** Fetches for the computer over mobile data, within the limits this phone's owner set. */
class Lender(private val store: LendStore, private val data: MobileData) {
    @Volatile
    private var running = 0
    val busy get() = running > 0
    val on get() = store.settings.on

    init {
        data.want(store.settings.on)
    }

    fun change(settings: LendSettings) {
        store.settings = settings
        data.want(settings.on)
    }

    fun status(): LendStatus {
        val settings = store.settings
        val now = data.conditions()
        val left = store.left
        val state = when {
            !settings.on -> "off"
            !now.available -> "no_network"
            now.roaming && !settings.roaming -> "roaming"
            now.saver -> "saver"
            now.battery != null && now.battery < LOW_BATTERY && !now.charging -> "battery"
            now.hot -> "hot"
            left <= 0 -> "quota"
            else -> "ok"
        }
        return LendStatus(state, now, left, store.usedToday, store.usedThisMonth, settings)
    }

    /** One line's work, until either side closes it. Blocking. */
    fun serve(line: Line) {
        line.connection.send(Outgoing.line())
        while (true) {
            val request = line.connection.receive() as? Incoming.Get ?: throw ProtocolException("not a request")
            count(1)
            try {
                fetch(line, request)
            } finally {
                count(-1)
                store.save()
            }
        }
    }

    /** Counts and tells in one step: else one line's end could undo the start of another. */
    @Synchronized
    private fun count(change: Int) {
        val before = running
        running = before + change
        if ((before > 0) != (running > 0)) data.busy(running > 0)
    }

    private fun fetch(line: Line, request: Incoming.Get) {
        val state = status().state
        if (state != "ok") return line.connection.send(Outgoing.failed(state))
        if (!mayFetch(request.url)) return line.connection.send(Outgoing.failed("refused"))
        val http = try {
            data.open(request.url)
        } catch (_: IOException) {
            return line.connection.send(Outgoing.failed("network"))
        }
        line.use(http) {
            http.instanceFollowRedirects = false
            http.useCaches = false
            http.connectTimeout = CONNECT_MS
            http.readTimeout = READ_MS
            // Otherwise it would ask for gzip by itself and unpack it, and no length would be right.
            http.setRequestProperty("Accept-Encoding", "identity")
            request.headers.forEach(http::setRequestProperty)
            val status = try {
                http.responseCode
            } catch (_: IOException) {
                -1
            }
            if (status !in 100..599) {
                line.connection.send(Outgoing.failed("network"))
            } else {
                line.connection.send(Outgoing.reply(status, headersOf(http)))
                pour(line.connection, http, status)
            }
        }
    }

    private fun headersOf(http: HttpURLConnection): Map<String, String> = http.headerFields
        .filter { (name, values) -> name != null && !name.startsWith("X-Android-") && values.isNotEmpty() }
        .entries.take(MAX_HEADERS).associate { (name, values) -> name to values.last() }

    private fun pour(connection: Connection, http: HttpURLConnection, status: Int) {
        val body = try {
            if (status >= 400) http.errorStream else http.inputStream
        } catch (_: IOException) {
            return connection.send(Outgoing.failed("network"))
        }
        val buffer = ByteArray(CHUNK)
        while (body != null) {
            val size = try {
                body.read(buffer)
            } catch (_: IOException) {
                return connection.send(Outgoing.failed("network"))
            }
            if (size < 0) break
            store.charge(size)
            val state = status().state
            if (state != "ok") return connection.send(Outgoing.failed(state))
            connection.sendData(buffer, size)
        }
        connection.send(Outgoing.end())
    }

    /** One connection to the computer that carries files, and the request it is busy with. */
    class Line(val connection: Connection) : AutoCloseable {
        private var http: HttpURLConnection? = null
        private var closed = false

        internal fun use(request: HttpURLConnection, work: () -> Unit) {
            synchronized(this) {
                if (closed) throw IOException("the line was closed")
                http = request
            }
            try {
                work()
            } finally {
                synchronized(this) { http = null }
                request.disconnect() // Also forgets the cookies and logins it was given.
            }
        }

        /** From any thread, also in the middle of a request. */
        override fun close() {
            val request = synchronized(this) {
                closed = true
                http
            }
            connection.close()
            request?.disconnect()
        }
    }

    companion object {
        const val LOW_BATTERY = 20
        const val MAX_LINES = 4
        private const val CHUNK = 64 * 1024
        private const val CONNECT_MS = 10_000
        private const val READ_MS = 15_000
        private const val MAX_HEADERS = 100

        /** Websites only, and nothing that listens on this phone itself. */
        fun mayFetch(url: String): Boolean {
            val parts = try {
                URI(url)
            } catch (_: URISyntaxException) {
                return false
            }
            val host = parts.host?.lowercase()?.trimEnd('.') ?: return false
            val here = host == "localhost" || host.endsWith(".localhost") || host == "0.0.0.0" ||
                host.startsWith("127.") || host in setOf("[::1]", "[::]") || host.startsWith("[::ffff:127.")
            return parts.scheme?.lowercase() in setOf("http", "https") && !here
        }
    }
}
