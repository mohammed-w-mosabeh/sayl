package io.github.mohammed_w_mosabeh.sayl.helper.core

private val LINK = Regex("""(?i)\b(?:https?://|magnet:\?)[^\s<>"«»]+""")
private const val MAX_LINK = 4096
const val MAX_LINKS = 100

/** Every link in a shared text, in order, once each. Apps often add words around them. */
fun linksIn(text: String): List<String> =
    LINK.findAll(text)
        .map { trimEnd(it.value) }
        .filter { it.length <= MAX_LINK && it.substringAfter(':').trimStart('/', '?').isNotEmpty() }
        .distinct()
        .take(MAX_LINKS)
        .toList()

/** Punctuation that ends the sentence, not the link. A closing bracket stays if the link opened it. */
private fun trimEnd(link: String): String {
    var end = link.length
    while (end > 0) {
        val last = link[end - 1]
        val unopened = when (last) {
            ')' -> link.take(end).count { it == ')' } > link.take(end).count { it == '(' }
            ']' -> link.take(end).count { it == ']' } > link.take(end).count { it == '[' }
            else -> last in ".,;:!?'…،؛؟"
        }
        if (!unopened) break
        end--
    }
    return link.take(end)
}
