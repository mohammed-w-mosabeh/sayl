package io.github.mohammed_w_mosabeh.sayl.helper.core

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File

class StoreTest {
    @get:Rule
    val folder = TemporaryFolder()
    private val file by lazy { File(folder.root, "link.json") }
    private val computer = Computer("pin", "PC", 6973, listOf("192.168.1.5"))

    private fun download(id: String, status: String, mine: Boolean = true) =
        Download(id, id, status, 0, 0, 0, mine, "")

    @Test
    fun `keeps everything when the app is closed`() {
        val store = Store(file)
        store.pair(computer)
        val (first, second) = store.share(listOf("https://a.example/1", "https://a.example/2"))
        store.answered(listOf(Answer(first.id, "added", "d1", ""), Answer("unknown", "added", "", "")))
        store.newlyFinished(listOf(download("d1", "completed")))

        val again = Store(file)
        assertEquals(computer, again.computer)
        assertEquals(listOf(first.copy(status = "added", download = "d1"), second), again.links)
        assertEquals(listOf(second), again.pending)
        assertEquals(emptyList<Download>(), again.newlyFinished(listOf(download("d1", "completed"))))
    }

    @Test
    fun `starts empty without a file or with a broken one`() {
        assertNull(Store(file).computer)
        file.writeText("{")
        assertNull(Store(file).computer)
        file.writeText("""{"links":3,"computer":[]}""")
        assertEquals(emptyList<SharedLink>(), Store(file).links)
    }

    @Test
    fun `does not queue the same unsent link twice`() {
        val store = Store(file)
        store.share(listOf("https://a.example/1"))
        assertEquals(emptyList<SharedLink>(), store.share(listOf("https://a.example/1")))
        store.answered(listOf(Answer(store.links.single().id, "added", "d", "")))
        assertEquals(1, store.share(listOf("https://a.example/1")).size) // Again on purpose.
    }

    @Test
    fun `announces each end once, and again after a retry`() {
        val store = Store(file)
        fun ended(vararg rows: Download) = store.newlyFinished(rows.toList()).map { it.id }
        assertEquals(emptyList<String>(), ended(download("a", "active"), download("b", "completed", mine = false)))
        assertEquals(listOf("a"), ended(download("a", "failed")))
        assertEquals(emptyList<String>(), ended(download("a", "failed")))
        assertEquals(emptyList<String>(), ended(download("a", "active")))
        assertEquals(listOf("a"), ended(download("a", "completed")))
        assertEquals(emptyList<String>(), ended(download("c", "canceled")))
    }

    @Test
    fun `another computer gets the unsent links but not the old answers`() {
        val store = Store(file)
        store.pair(computer)
        val (sent, unsent) = store.share(listOf("https://a.example/1", "https://a.example/2"))
        store.answered(listOf(Answer(sent.id, "waiting", "", "")))
        store.pair(computer.copy(name = "PC 2"))
        assertEquals(2, store.links.size)
        store.pair(computer.copy(pin = "other"))
        assertEquals(listOf(unsent), store.links)
        store.unpair()
        assertNull(store.computer)
        assertEquals(emptyList<SharedLink>(), store.links)
    }

    @Test
    fun `follows the computer to a new address`() {
        val store = Store(file)
        store.moved("x", 1, listOf("10.0.0.1"))
        assertNull(store.computer)
        store.pair(computer)
        store.moved("New", 0, emptyList())
        assertEquals(computer.copy(name = "New"), store.computer)
        store.moved("New", 7000, listOf("10.0.0.1"))
        assertEquals(Computer("pin", "New", 7000, listOf("10.0.0.1")), Store(file).computer)
    }
}
