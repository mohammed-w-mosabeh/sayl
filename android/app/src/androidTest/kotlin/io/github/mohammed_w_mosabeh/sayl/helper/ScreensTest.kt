package io.github.mohammed_w_mosabeh.sayl.helper

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextInput
import androidx.test.ext.junit.runners.AndroidJUnit4
import io.github.mohammed_w_mosabeh.sayl.helper.core.Download
import io.github.mohammed_w_mosabeh.sayl.helper.core.LendSettings
import io.github.mohammed_w_mosabeh.sayl.helper.core.LinkState
import io.github.mohammed_w_mosabeh.sayl.helper.core.SharedLink
import io.github.mohammed_w_mosabeh.sayl.helper.core.Status
import io.github.mohammed_w_mosabeh.sayl.helper.core.pinOf
import io.github.mohammed_w_mosabeh.sayl.helper.phone.Keys
import io.github.mohammed_w_mosabeh.sayl.helper.ui.Actions
import io.github.mohammed_w_mosabeh.sayl.helper.ui.HomeScreen
import io.github.mohammed_w_mosabeh.sayl.helper.ui.PairScreen
import io.github.mohammed_w_mosabeh.sayl.helper.ui.SaylTheme
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import java.security.Signature

/** On an emulator, in CI: what a computer's JVM cannot check. */
@RunWith(AndroidJUnit4::class)
class ScreensTest {
    @get:Rule
    val screen = createComposeRule()

    @Test
    fun aCodeCanBePasted() {
        val codes = mutableListOf<String>()
        screen.setContent { SaylTheme { PairScreen(null, true, { codes += it }) {} } }
        screen.onNodeWithTag("use-code").assertIsNotEnabled()
        screen.onNodeWithTag("code").performTextInput("sayl://pair?v=1")
        screen.onNodeWithTag("use-code").performClick()
        assertEquals(listOf("sayl://pair?v=1"), codes)
    }

    @Test
    fun theQueueAndItsButtons() {
        val paused = mutableListOf<String>()
        val state = LinkState(
            status = Status.ONLINE,
            computer = "Laptop",
            downloads = listOf(
                Download("a", "mine.iso", "active", 100, 50, 10, mine = true, error = ""),
                Download("b", "other.iso", "completed", 100, 100, 0, mine = false, error = ""),
            ),
            links = listOf(SharedLink("l", "https://a.example/x")),
        )
        screen.setContent { SaylTheme { HomeScreen(state, Actions(pause = { paused += it.id })) } }
        listOf("Laptop", "mine.iso", "other.iso", "https://a.example/x").forEach {
            screen.onNodeWithText(it).assertIsDisplayed()
        }
        screen.onNodeWithText("Pause").performClick()
        assertEquals(listOf("a"), paused)
    }

    @Test
    fun lendingIsSwitchedOnByHand() {
        val chosen = mutableListOf<LendSettings>()
        val state = LinkState(status = Status.ONLINE, computer = "Laptop")
        screen.setContent { SaylTheme { HomeScreen(state, Actions(lend = { chosen += it })) } }
        screen.onNodeWithTag("lend").performClick()
        assertEquals(listOf(LendSettings(on = true)), chosen)
    }

    @Test
    fun theKeystoreKeySignsForTls() {
        val identity = Keys.identity()
        val data = "handshake".encodeToByteArray()
        val signed = Signature.getInstance("SHA256withECDSA").run {
            initSign(identity.key)
            update(data)
            sign()
        }
        Signature.getInstance("SHA256withECDSA").run {
            initVerify(identity.certificate.publicKey)
            update(data)
            check(verify(signed))
        }
        assertEquals(pinOf(identity.certificate.publicKey), pinOf(Keys.identity().certificate.publicKey))
    }
}
