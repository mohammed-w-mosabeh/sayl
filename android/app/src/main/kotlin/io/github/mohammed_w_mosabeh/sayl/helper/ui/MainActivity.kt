package io.github.mohammed_w_mosabeh.sayl.helper.ui

import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import io.github.mohammed_w_mosabeh.sayl.helper.SaylApp
import io.github.mohammed_w_mosabeh.sayl.helper.core.Status
import io.github.mohammed_w_mosabeh.sayl.helper.phone.LineService

class MainActivity : ComponentActivity() {
    private val app get() = application as SaylApp

    /** A code that another app opened us with. Nothing happens until the person agrees. */
    private var offered by mutableStateOf<String?>(null)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        if (savedInstanceState == null) offered = intent.dataString
        setContent {
            SaylTheme {
                HelperScreen(app.client, offered) { offered = null }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        intent.dataString?.let { offered = it }
    }

    override fun onStart() {
        super.onStart()
        app.hold()
    }

    override fun onPause() {
        // The last moment Android lets us start it.
        val client = app.client
        if (!isChangingConfigurations && client.state.value.status == Status.ONLINE && client.needsLine()) {
            LineService.start(this)
        }
        super.onPause()
    }

    override fun onStop() {
        app.release()
        super.onStop()
    }
}
