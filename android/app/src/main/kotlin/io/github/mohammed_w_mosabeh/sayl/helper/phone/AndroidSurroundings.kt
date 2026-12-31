package io.github.mohammed_w_mosabeh.sayl.helper.phone

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.os.Build
import android.provider.Settings
import io.github.mohammed_w_mosabeh.sayl.helper.core.Download
import io.github.mohammed_w_mosabeh.sayl.helper.core.Surroundings
import java.util.concurrent.CopyOnWriteArraySet
import javax.net.SocketFactory

class AndroidSurroundings(
    private val context: Context,
    private val networkChanged: () -> Unit,
) : Surroundings {
    private val local = CopyOnWriteArraySet<Network>()

    override val deviceName: String
        get() = Settings.Global.getString(context.contentResolver, Settings.Global.DEVICE_NAME)
            ?.takeIf(String::isNotBlank) ?: "${Build.MANUFACTURER} ${Build.MODEL}"

    override fun identity() = Keys.identity()

    /** Wi-Fi without internet is not Android's default network, but the computer is on it. The
     * default comes last: it also covers a computer that uses this phone's own hotspot. */
    override fun sockets(): List<SocketFactory> = local.map { it.socketFactory } + SocketFactory.getDefault()

    override suspend fun discover(pin: String) = Discovery(context).addresses(pin)

    override fun finished(download: Download) = Notifications.finished(context, download)

    fun watchNetworks() {
        val request = NetworkRequest.Builder()
            .addTransportType(NetworkCapabilities.TRANSPORT_WIFI)
            .addTransportType(NetworkCapabilities.TRANSPORT_ETHERNET)
            .removeCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
            .build()
        context.getSystemService(ConnectivityManager::class.java).registerNetworkCallback(
            request,
            object : ConnectivityManager.NetworkCallback() {
                override fun onAvailable(network: Network) {
                    local.add(network)
                    networkChanged()
                }

                override fun onLost(network: Network) {
                    local.remove(network)
                }
            },
        )
    }
}
