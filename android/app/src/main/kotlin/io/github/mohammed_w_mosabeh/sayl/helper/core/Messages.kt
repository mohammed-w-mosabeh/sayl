package io.github.mohammed_w_mosabeh.sayl.helper.core

import org.json.JSONArray
import org.json.JSONException
import org.json.JSONObject

const val PROTOCOL = 1
private const val MAX_ROWS = 500

data class Download(
    val id: String,
    val name: String,
    val status: String,
    val total: Long,
    val done: Long,
    val speed: Long,
    val mine: Boolean,
    val error: String,
) {
    val finished get() = status in FINISHED
    val canPause get() = mine && status in setOf("queued", "probing", "active")
    val canResume get() = mine && status in setOf("paused", "failed", "needs_refresh")

    companion object {
        val FINISHED = setOf("completed", "failed", "canceled")
    }
}

/** What became of one link. `reason` is a short code, only for "refused". */
data class Answer(val id: String, val status: String, val download: String, val reason: String)

/** Everything a computer may say. An unknown message is null: a newer Sayl may know more. */
sealed interface Incoming {
    data class Welcome(
        val name: String,
        val addresses: List<String>,
        val port: Int,
        val autoStart: Boolean,
    ) : Incoming
    data class Paired(val name: String) : Incoming
    data class Queue(val downloads: List<Download>) : Incoming
    data class Added(val links: List<Answer>) : Incoming
    data class Error(val code: String) : Incoming
    data object Pong : Incoming

    /** Please open this many lines for files. */
    data class Lines(val count: Int) : Incoming

    /** On a line: fetch this. Never printed: the headers may hold a login. */
    class Get(val url: String, val headers: Map<String, String>) : Incoming

    companion object {
        fun parse(data: ByteArray): Incoming? {
            val json = try {
                JSONObject(data.decodeToString())
            } catch (error: JSONException) {
                throw ProtocolException("not a message: ${error.javaClass.simpleName}")
            }
            return when (json.optString("type")) {
                "welcome" -> Welcome(
                    cleanName(json.optString("name")),
                    json.optJSONArray("addresses").texts().filter(::isLanAddress).take(MAX_ADDRESSES),
                    json.optInt("port"),
                    json.optBoolean("auto_start"),
                )
                "paired" -> Paired(cleanName(json.optString("name")))
                "queue" -> Queue(json.optJSONArray("downloads").objects().take(MAX_ROWS).map(::download))
                "added" -> Added(
                    json.optJSONArray("links").objects().take(MAX_LINKS).map {
                        Answer(it.optString("id"), it.optString("status"), it.optString("download"), it.optString("reason"))
                    },
                )
                "error" -> Error(json.optString("code"))
                "pong" -> Pong
                "lines" -> Lines(json.optInt("count").coerceIn(0, Lender.MAX_LINES))
                "get" -> Get(
                    json.optString("url"),
                    json.optJSONObject("headers")?.let { all -> all.keys().asSequence().associateWith(all::optString) }.orEmpty(),
                )
                else -> null
            }
        }

        private fun download(json: JSONObject) = Download(
            json.optString("id"),
            json.optString("name").take(300),
            json.optString("status"),
            json.optLong("total"),
            json.optLong("done"),
            json.optLong("speed"),
            json.optBoolean("mine"),
            json.optString("error").take(300),
        )
    }
}

/** Everything this app says. */
object Outgoing {
    fun hello(app: String, name: String) = message("hello", "v" to PROTOCOL, "app" to app, "name" to name)

    fun pair(code: String, name: String, certificate: String) =
        message("pair", "v" to PROTOCOL, "code" to code, "name" to name, "certificate" to certificate)

    fun add(links: List<SharedLink>) = message(
        "add",
        "links" to JSONArray(links.map { JSONObject().put("id", it.id).put("url", it.url) }),
    )

    fun pause(download: String) = message("pause", "download" to download)

    fun resume(download: String) = message("resume", "download" to download)

    fun source(status: LendStatus) = message(
        "source",
        "state" to status.state,
        "battery" to (status.conditions.battery ?: JSONObject.NULL),
        "charging" to status.conditions.charging,
        "hot" to status.conditions.hot,
        "left" to status.left,
    )

    fun line() = message("line", "v" to PROTOCOL)

    fun reply(status: Int, headers: Map<String, String>) =
        message("reply", "status" to status, "headers" to JSONObject(headers))

    fun end() = message("end")

    fun failed(code: String) = message("failed", "code" to code)

    fun ping() = message("ping")

    private fun message(type: String, vararg values: Pair<String, Any>): ByteArray =
        JSONObject().put("type", type).apply { values.forEach { (key, value) -> put(key, value) } }
            .toString().encodeToByteArray()
}

fun JSONArray?.objects(): List<JSONObject> = this?.let { (0 until length()).mapNotNull(::optJSONObject) }.orEmpty()

fun JSONArray?.texts(): List<String> = this?.let { (0 until length()).map(::optString) }.orEmpty()
