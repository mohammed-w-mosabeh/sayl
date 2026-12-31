package io.github.mohammed_w_mosabeh.sayl.helper.core

import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.runInterruptible
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import java.io.EOFException
import java.io.IOException
import java.util.Base64
import javax.net.SocketFactory
import javax.net.ssl.SSLException

enum class Status { UNPAIRED, OFFLINE, CONNECTING, ONLINE, REMOVED, OUTDATED }

data class LinkState(
    val status: Status = Status.OFFLINE,
    val computer: String = "",
    val autoStart: Boolean = false,
    val downloads: List<Download> = emptyList(),
    val links: List<SharedLink> = emptyList(),
    val lending: LendStatus = LendStatus(),
)

/** Why pairing failed: a short code from the computer, or one of our own. */
class PairingException(val code: String) : IOException(code)

/** What the client needs from the phone. A test passes plain ones. */
interface Surroundings {
    val deviceName: String
    fun identity(): Identity

    /** Ways out to the local network, best first: Wi-Fi may be there without being the default. */
    fun sockets(): List<SocketFactory> = listOf(SocketFactory.getDefault())

    /** Where the computer announces itself now, if it does. May take a few seconds. */
    suspend fun discover(pin: String): List<String> = emptyList()

    /** A download this phone sent has ended. */
    fun finished(download: Download) = Unit
}

/** Keeps the line to the paired computer, for as long as someone runs [stayConnected]. */
class LinkClient(
    private val store: Store,
    private val phone: Surroundings,
    private val lender: Lender,
    private val io: CoroutineDispatcher = Dispatchers.IO,
) {
    private val states = MutableStateFlow(LinkState())
    val state: StateFlow<LinkState> = states.asStateFlow()
    private val wake = Channel<Unit>(Channel.CONFLATED)
    private val lendingChanged = Channel<Unit>(Channel.CONFLATED)

    @Volatile
    private var line: Connection? = null

    /** Why the computer turned us away. Stands until it lets us in or we are paired again. */
    @Volatile
    private var verdict: Status? = null

    init {
        refresh()
    }

    private fun refresh() = states.update {
        val computer = store.computer
        it.copy(
            status = if (computer == null) Status.UNPAIRED else if (it.status == Status.UNPAIRED) Status.OFFLINE else it.status,
            computer = computer?.name.orEmpty(),
            links = store.links,
            lending = lender.status(),
        )
    }

    private fun status(status: Status) = states.update { it.copy(status = status) }

    /** Try again now: the network changed, or someone is looking. */
    fun nudge() {
        wake.trySend(Unit)
    }

    /** The battery, the mobile network, or a setting: see whether the computer should know. */
    fun lendingMoved() {
        lendingChanged.trySend(Unit)
    }

    suspend fun lend(settings: LendSettings) {
        withContext(io) { lender.change(settings) }
        refresh()
        lendingMoved()
    }

    /** Use the code from the screen. Replaces a computer that was paired before. */
    suspend fun pair(link: PairingLink) {
        val computer = Computer(link.pin, link.name, link.port, link.addresses)
        val certificate = Base64.getEncoder().encodeToString(withContext(io) { phone.identity().certificate.encoded })
        val answer = withContext(io) {
            dial(computer, link.addresses, null).use { connection ->
                connection.send(Outgoing.pair(link.code, phone.deviceName, certificate))
                connection.receive()
            }
        }
        when (answer) {
            is Incoming.Paired -> withContext(io) { store.pair(computer.copy(name = answer.name)) }
            is Incoming.Error -> throw PairingException(answer.code)
            else -> throw PairingException("bad_message")
        }
        verdict = null
        states.value = LinkState()
        refresh()
        withContext(io) { line?.close() }
        nudge()
    }

    suspend fun unpair() {
        withContext(io) {
            store.unpair()
            line?.close()
        }
        states.value = LinkState()
        refresh()
    }

    /** Remember the links, and send them now or whenever the computer is next reachable. */
    suspend fun share(urls: List<String>): Int {
        val added = withContext(io) { store.share(urls) }
        refresh()
        if (!say(Outgoing.add(added), added.isNotEmpty())) nudge()
        return added.size
    }

    suspend fun drop(link: String) {
        withContext(io) { store.drop(link) }
        refresh()
    }

    suspend fun pause(download: String) = say(Outgoing.pause(download))

    suspend fun resume(download: String) = say(Outgoing.resume(download))

    /** False when there is no line, or it just broke: the reader notices and reconnects. */
    private suspend fun say(message: ByteArray, wanted: Boolean = true): Boolean = withContext(io) {
        val connection = line?.takeIf { wanted } ?: return@withContext false
        try {
            connection.send(message)
            true
        } catch (_: IOException) {
            connection.close()
            false
        }
    }

    /** Runs until cancelled, reconnecting with growing pauses that [nudge] cuts short. */
    suspend fun stayConnected() {
        var pause = FIRST_PAUSE_MS
        var unwelcome = 0
        while (true) {
            val computer = store.computer
            if (computer == null) {
                refresh()
                wake.receive()
                continue
            }
            var reached = false
            val stop = try {
                status(Status.CONNECTING)
                val connection = connect(computer)
                reached = true
                converse(connection)
            } catch (error: IOException) {
                reached = reached || error is UnwelcomeException
                null
            }
            if (state.value.status == Status.ONLINE) {
                pause = FIRST_PAUSE_MS
                unwelcome = 0
                verdict = null
            } else if (reached && ++unwelcome >= UNWELCOME_LIMIT) {
                // It proved its key and then hung up on ours, again and again. Its alert that says
                // so is often lost, because it closes the line while our first message is under way.
                verdict = Status.REMOVED
                unwelcome = 0
            }
            if (stop != null) verdict = stop
            if (store.computer == null) continue
            val final = verdict
            if (final != null && store.computer?.pin == computer.pin) {
                wake.tryReceive() // An old nudge must not undo the news.
                status(final)
                wake.receive() // Only the person can change this, by pairing or updating.
                continue
            }
            status(Status.OFFLINE)
            withTimeoutOrNull(pause) { wake.receive() }
            pause = (pause * 2).coerceAtMost(LONGEST_PAUSE_MS)
        }
    }

    private suspend fun connect(computer: Computer): Connection = try {
        withContext(io) { dial(computer, computer.addresses, phone.identity()) }
    } catch (error: IOException) {
        // It may have a new address. Asking the network takes seconds, so only now.
        val found = phone.discover(computer.pin).filter(::isLanAddress) - computer.addresses.toSet()
        if (found.isEmpty()) throw error
        withContext(io) { dial(computer, found, phone.identity()) }
    }

    private fun dial(computer: Computer, addresses: List<String>, identity: Identity?): Connection {
        var last: IOException? = null
        for (sockets in phone.sockets()) {
            for (address in addresses) {
                try {
                    return Connection.open(address, computer.port, computer.pin, identity, sockets)
                } catch (error: IOException) {
                    // What the computer itself said matters more than an address nobody has.
                    if (last !is UnwelcomeException && last !is WrongComputerException) last = error
                }
            }
        }
        throw last ?: IOException("no address to try")
    }

    /** Until the line breaks (null), or for a reason that trying again cannot fix. */
    private suspend fun converse(connection: Connection): Status? = coroutineScope {
        val closer = launch(start = CoroutineStart.UNDISPATCHED) {
            try {
                while (true) {
                    delay(PING_MS)
                    withContext(io) { runCatching { connection.send(Outgoing.ping()) } }
                }
            } finally {
                line = null
                connection.close() // Also what ends a blocked read when we are cancelled.
            }
        }
        val lines = OpenLines()
        val reporter = launch { reportLending(connection) }
        try {
            withContext(io) { connection.send(Outgoing.hello("sayl-helper", phone.deviceName)) }
            listen(connection) { count -> repeat(count) { launch(io) { carry(lines) } } }
        } catch (error: SSLException) {
            // Our key is no longer in the computer's list, so it broke off the handshake.
            if (state.value.status == Status.CONNECTING && refusedKey(error)) Status.REMOVED else null
        } catch (_: EOFException) {
            null
        } finally {
            closer.cancel()
            reporter.cancel()
            lines.close() // Before waiting for them: a blocked read ends only this way.
        }
    }

    /** Lines that carry files. They live no longer than the connection that asked for them. */
    private class OpenLines {
        private val open = mutableSetOf<Lender.Line>()
        private var closed = false

        @Synchronized
        fun add(line: Lender.Line): Boolean {
            // Twice as many: one that just ended may take a moment to notice while its successor comes.
            if (closed || open.size >= 2 * Lender.MAX_LINES) return false
            return open.add(line)
        }

        @Synchronized
        fun remove(line: Lender.Line) {
            open.remove(line)
        }

        fun close() {
            synchronized(this) {
                closed = true
                open.toList()
            }.forEach { it.close() }
        }
    }

    private fun carry(lines: OpenLines) {
        val computer = store.computer ?: return
        try {
            Lender.Line(dial(computer, computer.addresses, phone.identity())).use { line ->
                if (!lines.add(line)) return
                try {
                    lender.serve(line)
                } finally {
                    lines.remove(line)
                }
            }
        } catch (_: IOException) {
            // Closed by the computer, which is how a line ends. It asks again when it needs one.
        }
    }

    /** Tells the computer what this phone lends now: soon after a change, and while bytes flow. */
    private suspend fun reportLending(connection: Connection) {
        var told: LendStatus? = null
        while (true) {
            val now = withContext(io) { lender.status() }
            if (line === connection && now != told) {
                told = now
                states.update { it.copy(lending = now) }
                say(Outgoing.source(now))
            }
            withTimeoutOrNull(if (lender.busy) BUSY_REPORT_MS else IDLE_REPORT_MS) { lendingChanged.receive() }
            delay(REPORT_GAP_MS)
        }
    }

    private suspend fun listen(connection: Connection, onLines: (Int) -> Unit): Status {
        while (true) {
            val message = runInterruptible(io) { connection.receive() } ?: continue
            if (message is Incoming.Lines) onLines(message.count)
            if (message is Incoming.Error) stopFor(message.code)?.let { return it }
            handle(connection, message)
        }
    }

    private fun stopFor(code: String) = when (code) {
        "not_paired" -> Status.REMOVED
        "version" -> Status.OUTDATED
        else -> null
    }

    private suspend fun handle(connection: Connection, message: Incoming) {
        when (message) {
            is Incoming.Welcome -> {
                val open = withContext(io) {
                    store.moved(message.name, message.port, message.addresses)
                    line = connection
                    store.open
                }
                states.update { it.copy(status = Status.ONLINE, autoStart = message.autoStart) }
                refresh()
                lendingMoved()
                open.chunked(MAX_LINKS).forEach { say(Outgoing.add(it)) }
            }
            is Incoming.Queue -> {
                states.update { it.copy(downloads = message.downloads) }
                withContext(io) { store.newlyFinished(message.downloads) }.forEach(phone::finished)
            }
            is Incoming.Added -> {
                withContext(io) { store.answered(message.links) }
                refresh()
            }
            is Incoming.Paired, is Incoming.Error, is Incoming.Lines, is Incoming.Get, Incoming.Pong -> Unit
        }
    }

    /** Worth staying connected for with the screen off. Lending is, but not a reason to wake up. */
    fun needsLine() = hasWork() || (lender.on && store.computer != null)

    /** Is there anything left that is worth a connection while nobody looks? */
    fun hasWork(): Boolean {
        if (store.computer == null || state.value.status in setOf(Status.REMOVED, Status.OUTDATED)) return false
        return store.pending.isNotEmpty() || state.value.downloads.any { it.mine && it.status in RUNNING }
    }

    private companion object {
        const val PING_MS = 30_000L
        const val UNWELCOME_LIMIT = 3
        const val REPORT_GAP_MS = 500L
        const val BUSY_REPORT_MS = 500L
        const val IDLE_REPORT_MS = 30_000L
        const val FIRST_PAUSE_MS = 1_000L
        const val LONGEST_PAUSE_MS = 60_000L
        val RUNNING = setOf("queued", "probing", "active")

        fun refusedKey(error: SSLException): Boolean {
            val text = generateSequence<Throwable>(error) { it.cause }.joinToString { it.message.orEmpty() }.lowercase()
            return listOf("unknown_ca", "unknown ca", "certificate_unknown", "bad_certificate", "bad certificate").any(text::contains)
        }
    }
}
