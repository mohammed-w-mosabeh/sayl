package io.github.mohammed_w_mosabeh.sayl.helper.core

import org.json.JSONArray
import org.json.JSONException
import org.json.JSONObject
import java.io.File
import java.io.IOException
import java.util.UUID

/** The paired computer. The pin is its identity; the addresses are only where it was last. */
data class Computer(val pin: String, val name: String, val port: Int, val addresses: List<String>)

/** A link this phone shared. The id stays the same however often it is sent. */
data class SharedLink(
    val id: String,
    val url: String,
    val status: String = PENDING,
    val download: String = "",
    val reason: String = "",
) {
    companion object {
        const val PENDING = "pending"
        const val WAITING = "waiting"
        const val REFUSED = "refused"
    }
}

/** What has to survive this app being closed: one small file, replaced whole. Safe across threads. */
class Store(private val file: File) {
    private var computerNow: Computer? = null
    private var linksNow: List<SharedLink> = emptyList()
    private var announced: Set<String> = emptySet()

    init {
        read()
    }

    @get:Synchronized
    val computer: Computer? get() = computerNow

    @get:Synchronized
    val links: List<SharedLink> get() = linksNow

    val pending: List<SharedLink> get() = links.filter { it.status == SharedLink.PENDING }

    /** What to send on every connection: links not sent yet, and ones not answered there when we
     * last heard. Sending a link again only asks what became of it. */
    val open: List<SharedLink>
        get() = links.filter { it.status == SharedLink.PENDING || it.status == SharedLink.WAITING }

    @Synchronized
    fun pair(computer: Computer) {
        if (computerNow?.pin != computer.pin) {
            linksNow = linksNow.filter { it.status == SharedLink.PENDING }
            announced = emptySet()
        }
        computerNow = computer
        write()
    }

    @Synchronized
    fun unpair() {
        computerNow = null
        linksNow = emptyList()
        announced = emptySet()
        write()
    }

    @Synchronized
    fun moved(name: String, port: Int, addresses: List<String>) {
        val known = computerNow ?: return
        val now = known.copy(
            name = name,
            port = port.takeIf { it in 1..65535 } ?: known.port,
            addresses = addresses.ifEmpty { known.addresses },
        )
        if (now != known) {
            computerNow = now
            write()
        }
    }

    @Synchronized
    fun share(urls: List<String>): List<SharedLink> {
        val waiting = pending.map { it.url }.toSet()
        val added = urls.filter { it !in waiting }.map { SharedLink(UUID.randomUUID().toString(), it) }
        linksNow = (linksNow + added).takeLast(MAX_KEPT)
        write()
        return added
    }

    @Synchronized
    fun answered(answers: List<Answer>) {
        val byId = answers.associateBy { it.id }
        linksNow = linksNow.map { link ->
            byId[link.id]?.let { link.copy(status = it.status, download = it.download, reason = it.reason) } ?: link
        }
        write()
    }

    @Synchronized
    fun drop(id: String) {
        linksNow = linksNow.filter { it.id != id }
        write()
    }

    /** This phone's downloads that ended since the last time, each once ever. */
    @Synchronized
    fun newlyFinished(downloads: List<Download>): List<Download> {
        val mine = downloads.filter { it.mine }
        val ended = mine.filter { it.status == "completed" || it.status == "failed" }
        val fresh = ended.filter { it.id !in announced }
        // One that runs again may end again, and is worth saying again.
        val running = mine.filterNot { it.finished }.map { it.id }.toSet()
        // The computer stops listing old ones, so what it does not mention can be forgotten.
        val next = announced.intersect(mine.map { it.id }.toSet()) - running + fresh.map { it.id }
        if (next != announced) {
            announced = next
            write()
        }
        return fresh
    }

    private fun read() {
        val json = try {
            JSONObject(file.readText())
        } catch (_: IOException) {
            return // The first start.
        } catch (_: JSONException) {
            return // Half a file cannot happen, but a broken one must not stop the app for good.
        }
        computerNow = json.optJSONObject("computer")?.let {
            Computer(it.optString("pin"), it.optString("name"), it.optInt("port"), it.optJSONArray("addresses").texts())
        }
        linksNow = json.optJSONArray("links").objects().map {
            SharedLink(
                it.optString("id"),
                it.optString("url"),
                it.optString("status"),
                it.optString("download"),
                it.optString("reason"),
            )
        }
        announced = json.optJSONArray("announced").texts().toSet()
    }

    private fun write() {
        val json = JSONObject()
        computerNow?.let {
            json.put(
                "computer",
                JSONObject().put("pin", it.pin).put("name", it.name).put("port", it.port)
                    .put("addresses", JSONArray(it.addresses)),
            )
        }
        json.put(
            "links",
            JSONArray(
                linksNow.map {
                    JSONObject().put("id", it.id).put("url", it.url).put("status", it.status)
                        .put("download", it.download).put("reason", it.reason)
                },
            ),
        )
        json.put("announced", JSONArray(announced.toList()))
        val next = File(file.path + ".new")
        next.outputStream().use { out ->
            out.write(json.toString().encodeToByteArray())
            out.fd.sync()
        }
        if (!next.renameTo(file)) throw IOException("cannot replace ${file.name}")
    }

    private companion object {
        const val MAX_KEPT = 500
    }
}
