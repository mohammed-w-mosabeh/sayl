package io.github.mohammed_w_mosabeh.sayl.helper.phone

import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.IBinder
import android.text.format.Formatter
import io.github.mohammed_w_mosabeh.sayl.helper.R
import io.github.mohammed_w_mosabeh.sayl.helper.SaylApp
import io.github.mohammed_w_mosabeh.sayl.helper.core.LinkState
import io.github.mohammed_w_mosabeh.sayl.helper.core.Status
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch

/**
 * Keeps the line up with the screen off while a download this phone sent is running, so it can
 * say when it ends, and while mobile data is lent. Gives up when the computer is gone; DeliveryJob then looks now and then.
 */
class LineService : Service() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private var holding = false
    private val app get() = application as SaylApp

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        startForeground(
            Notifications.SERVICE_ID,
            Notifications.line(this, text(app.client.state.value), stop()),
            ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE,
        )
        if (intent?.action == STOP) {
            val lending = app.client.state.value.lending.settings
            if (lending.on) app.scope.launch { app.client.lend(lending.copy(on = false)) }
            stopSelf()
        } else if (!holding) {
            holding = true
            app.hold()
            scope.launch { stopWhenIdle() }
        }
        return START_NOT_STICKY
    }

    private suspend fun stopWhenIdle() {
        app.client.state.map { (it.status == Status.ONLINE && app.client.needsLine()) to text(it) }
            .distinctUntilChanged()
            .collectLatest { (busy, text) ->
                getSystemService(android.app.NotificationManager::class.java)
                    .notify(Notifications.SERVICE_ID, Notifications.line(this, text, stop()))
                if (!busy) {
                    delay(IDLE_MS)
                    stopSelf()
                }
            }
    }

    private fun text(state: LinkState): String {
        val running = state.downloads.count { it.mine && it.status == "active" }
        return when {
            state.status != Status.ONLINE -> getString(R.string.line_connecting, state.computer)
            state.lending.settings.on -> getString(
                R.string.line_lending,
                Formatter.formatShortFileSize(this, state.lending.usedToday),
            )
            running > 0 -> resources.getQuantityString(R.plurals.line_running, running, running)
            else -> getString(R.string.line_connected, state.computer)
        }
    }

    private fun stop(): PendingIntent = PendingIntent.getService(
        this,
        0,
        Intent(this, LineService::class.java).setAction(STOP),
        PendingIntent.FLAG_IMMUTABLE,
    )

    override fun onDestroy() {
        scope.cancel()
        if (holding) app.release()
        super.onDestroy()
    }

    companion object {
        private const val STOP = "stop"
        private const val IDLE_MS = 45_000L

        /** Only while one of our screens is visible: Android refuses it from the background. */
        fun start(context: Context) {
            context.startForegroundService(Intent(context, LineService::class.java))
        }
    }
}
