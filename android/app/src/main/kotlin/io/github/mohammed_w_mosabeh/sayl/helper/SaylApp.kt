package io.github.mohammed_w_mosabeh.sayl.helper

import android.app.Application
import io.github.mohammed_w_mosabeh.sayl.helper.core.LendStore
import io.github.mohammed_w_mosabeh.sayl.helper.core.Lender
import io.github.mohammed_w_mosabeh.sayl.helper.core.LinkClient
import io.github.mohammed_w_mosabeh.sayl.helper.core.Store
import io.github.mohammed_w_mosabeh.sayl.helper.phone.AndroidMobileData
import io.github.mohammed_w_mosabeh.sayl.helper.phone.AndroidSurroundings
import io.github.mohammed_w_mosabeh.sayl.helper.phone.DeliveryJob
import io.github.mohammed_w_mosabeh.sayl.helper.phone.Notifications
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import java.io.File

/** Owns the one line to the computer. It is up while a screen, the service, or a job holds it. */
class SaylApp : Application() {
    val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    lateinit var client: LinkClient
        private set
    private lateinit var store: Store
    private var holders = 0
    private var connection: Job? = null

    override fun onCreate() {
        super.onCreate()
        Notifications.createChannels(this)
        store = Store(File(filesDir, "link.json"))
        val mobile = AndroidMobileData(this) { client.lendingMoved() }
        val lender = Lender(LendStore(File(filesDir, "lending.json")), mobile)
        val surroundings = AndroidSurroundings(this) { client.nudge() }
        client = LinkClient(store, surroundings, lender)
        surroundings.watchNetworks()
    }

    /** On the main thread, like [release]. */
    fun hold() {
        if (holders++ == 0) connection = scope.launch { client.stayConnected() }
        client.nudge()
    }

    fun release() {
        if (--holders > 0) return
        connection?.cancel()
        connection = null
        DeliveryJob.plan(this, store.open.isNotEmpty() || client.hasWork())
    }
}
