package io.github.mohammed_w_mosabeh.sayl.helper.core

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.cancel
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assume.assumeTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.File
import java.net.HttpURLConnection
import java.net.URI
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit

/** This app's client against a real sayld. tests/android_interop.py starts one and runs this. */
class InteropTest {
    @get:Rule
    val folder = TemporaryFolder()

    @Test
    fun `pairs with sayld, downloads a shared link, and notices its removal`(): Unit = runBlocking {
        val offer = PairingLink.parse(System.getProperty("sayl.pair").orEmpty())
        assumeTrue("needs SAYL_PAIR", offer != null)
        val key = TestKey(folder.root, "phone")
        val finished = LinkedBlockingQueue<Download>()
        val phone = object : Surroundings {
            override val deviceName = "Interop"
            override fun identity() = key.identity
            override fun finished(download: Download) {
                finished.add(download)
            }
        }
        // This computer's own network plays the mobile one.
        val mobile = object : MobileData {
            override fun conditions() = Conditions(available = true, battery = 90)
            override fun open(url: String) = URI(url).toURL().openConnection() as HttpURLConnection
        }
        val lending = LendStore(File(folder.root, "lending.json"))
        val client = LinkClient(Store(File(folder.root, "link.json")), phone, Lender(lending, mobile))
        client.lend(LendSettings(on = true))
        client.pair(offer!!)
        val scope = CoroutineScope(Dispatchers.Default)
        try {
            scope.launch { client.stayConnected() }
            withTimeout(15_000) {
                client.state.first { it.status == Status.ONLINE }
                client.share(listOf(checkNotNull(System.getProperty("sayl.link"))))
                client.state.first { state -> state.links.singleOrNull()?.status == "added" }
            }
            assertEquals("completed", finished.poll(30, TimeUnit.SECONDS)?.status)
            // The script now lets this phone fetch the file for the computer, and then removes it.
            withTimeout(45_000) { client.state.first { it.status == Status.REMOVED } }
            assertTrue("nothing was fetched here", lending.usedToday >= 3_000_000)
        } finally {
            scope.cancel()
        }
    }
}
