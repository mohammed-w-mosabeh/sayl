package io.github.mohammed_w_mosabeh.sayl.helper.core

import java.net.URI
import java.net.URLDecoder

/** What Sayl's QR code says. Everything in it is checked: anyone can print a code. */
data class PairingLink(
    val pin: String,
    val code: String,
    val port: Int,
    val addresses: List<String>,
    val name: String,
) {
    companion object {
        const val MAX_LENGTH = 1000
        private val PIN = Regex("[A-Za-z0-9_-]{43}")
        private val CODE = Regex("[A-Za-z0-9_-]{8,64}")

        fun parse(text: String): PairingLink? {
            if (text.length > MAX_LENGTH) return null
            val uri = runCatching { URI(text.trim()) }.getOrNull() ?: return null
            if (!uri.scheme.equals("sayl", ignoreCase = true) || uri.host != "pair") return null
            val values = runCatching {
                uri.rawQuery.orEmpty().split('&').associate { part ->
                    part.substringBefore('=') to
                        URLDecoder.decode(part.substringAfter('=', ""), Charsets.UTF_8.name())
                }
            }.getOrNull() ?: return null
            if (values["v"] != "1") return null
            val addresses = values["a"].orEmpty().split(',').filter(::isLanAddress).distinct().take(MAX_ADDRESSES)
            return PairingLink(
                pin = values["k"]?.takeIf(PIN::matches) ?: return null,
                code = values["c"]?.takeIf(CODE::matches) ?: return null,
                port = values["p"]?.toIntOrNull()?.takeIf { it in 1..65535 } ?: return null,
                addresses = addresses.ifEmpty { return null },
                name = cleanName(values["n"].orEmpty()),
            )
        }
    }
}

const val MAX_ADDRESSES = 8
private const val MAX_NAME = 60

/** Only addresses on a home or office network, and never a name that would need DNS. */
fun isLanAddress(text: String): Boolean {
    if (':' in text) {
        val head = text.lowercase()
        return Regex("f[cd][0-9a-f]{2}:[0-9a-f:]{1,40}").matches(head)
    }
    val parts = text.split('.')
    if (parts.size != 4 || parts.any { !Regex("0|[1-9][0-9]{0,2}").matches(it) || it.toInt() > 255 }) return false
    val (first, second) = parts.map(String::toInt)
    return first == 10 || (first == 172 && second in 16..31) || (first == 192 && second == 168)
}

/** A computer's name as people see it: no control or direction characters. */
fun cleanName(text: String): String =
    text.filterNot { it.isISOControl() || it in '\u200e'..'\u200f' || it in '\u202a'..'\u202e' || it in '\u2066'..'\u2069' }
        .trim().take(MAX_NAME).ifEmpty { "Sayl" }
