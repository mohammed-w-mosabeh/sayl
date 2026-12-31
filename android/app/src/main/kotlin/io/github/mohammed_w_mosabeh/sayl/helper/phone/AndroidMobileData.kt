package io.github.mohammed_w_mosabeh.sayl.helper.phone

import android.annotation.SuppressLint
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.os.BatteryManager
import android.os.PowerManager
import io.github.mohammed_w_mosabeh.sayl.helper.core.Conditions
import io.github.mohammed_w_mosabeh.sayl.helper.core.MobileData
import java.io.IOException
import java.net.HttpURLConnection
import java.net.URL

/** Holds on to the mobile network while Wi-Fi is also up, which Android does only on request. */
class AndroidMobileData(private val context: Context, private val changed: () -> Unit) : MobileData {
    private val connectivity = context.getSystemService(ConnectivityManager::class.java)
    private val power = context.getSystemService(PowerManager::class.java)
    private val awake = power.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "sayl:lending").apply { setReferenceCounted(false) }

    @Volatile
    private var network: Network? = null

    @Volatile
    private var roaming = false

    @Volatile
    private var battery: Intent? = null
    private var wanted = false

    private val callback = object : ConnectivityManager.NetworkCallback() {
        override fun onCapabilitiesChanged(now: Network, capabilities: NetworkCapabilities) {
            roaming = !capabilities.hasCapability(NetworkCapabilities.NET_CAPABILITY_NOT_ROAMING)
            network = now
            changed()
        }

        override fun onLost(lost: Network) {
            if (network == lost) network = null
            changed()
        }
    }

    private val batteryChanged = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            battery = intent
            changed()
        }
    }

    @Synchronized
    override fun want(on: Boolean) {
        if (on == wanted) return
        wanted = on
        if (on) {
            battery = context.registerReceiver(batteryChanged, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
            connectivity.requestNetwork(
                NetworkRequest.Builder()
                    .addTransportType(NetworkCapabilities.TRANSPORT_CELLULAR)
                    .addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
                    .build(),
                callback,
            )
        } else {
            connectivity.unregisterNetworkCallback(callback)
            context.unregisterReceiver(batteryChanged)
            network = null
        }
    }

    override fun conditions(): Conditions {
        val now = battery
        val level = now?.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) ?: -1
        val scale = now?.getIntExtra(BatteryManager.EXTRA_SCALE, 100) ?: 100
        val tenths = now?.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, 0) ?: 0
        return Conditions(
            available = network != null,
            roaming = roaming,
            saver = connectivity.restrictBackgroundStatus == ConnectivityManager.RESTRICT_BACKGROUND_STATUS_ENABLED,
            battery = if (level >= 0 && scale > 0) level * 100 / scale else null,
            charging = (now?.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) ?: 0) != 0,
            hot = tenths >= HOT_TENTHS || power.currentThermalStatus >= PowerManager.THERMAL_STATUS_SEVERE,
        )
    }

    // No timeout: every request has its own, and the last one to end lets go.
    @SuppressLint("WakelockTimeout")
    override fun busy(on: Boolean) {
        if (on) awake.acquire() else awake.release()
    }

    override fun open(url: String): HttpURLConnection {
        val mobile = network ?: throw IOException("no mobile data")
        return mobile.openConnection(URL(url)) as? HttpURLConnection ?: throw IOException("not a website")
    }

    private companion object {
        const val HOT_TENTHS = 430 // 43 °C, in the tenths of a degree Android counts in.
    }
}
