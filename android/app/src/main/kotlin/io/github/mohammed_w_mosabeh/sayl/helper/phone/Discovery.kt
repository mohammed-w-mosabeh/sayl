package io.github.mohammed_w_mosabeh.sayl.helper.phone

import android.content.Context
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import android.os.Build
import android.os.ext.SdkExtensions
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.withTimeoutOrNull
import java.net.InetAddress

/**
 * Asks the network where the paired computer is. The answer is only a hint: whoever is there
 * still has to prove the pinned key.
 */
class Discovery(context: Context) {
    private val manager = context.getSystemService(NsdManager::class.java)

    suspend fun addresses(pin: String): List<String> {
        val name = "Sayl ${pin.take(SHORT_ID)}"
        val found = CompletableDeferred<NsdServiceInfo>()
        val search = object : NsdManager.DiscoveryListener {
            override fun onServiceFound(service: NsdServiceInfo) {
                if (service.serviceName == name) found.complete(service)
            }

            override fun onStartDiscoveryFailed(type: String, error: Int) = Unit
            override fun onStopDiscoveryFailed(type: String, error: Int) = Unit
            override fun onDiscoveryStarted(type: String) = Unit
            override fun onDiscoveryStopped(type: String) = Unit
            override fun onServiceLost(service: NsdServiceInfo) = Unit
        }
        manager.discoverServices(TYPE, NsdManager.PROTOCOL_DNS_SD, search)
        return try {
            withTimeoutOrNull(WAIT_MS) { resolve(found.await()) }.orEmpty().mapNotNull { it.hostAddress }
        } finally {
            // Refused when the search never started.
            runCatching { manager.stopServiceDiscovery(search) }
        }
    }

    private suspend fun resolve(service: NsdServiceInfo): List<InetAddress> {
        val result = CompletableDeferred<List<InetAddress>>()
        @Suppress("DEPRECATION") // Its replacement needs Android 14, and this still works there.
        manager.resolveService(
            service,
            object : NsdManager.ResolveListener {
                override fun onServiceResolved(info: NsdServiceInfo) {
                    result.complete(all(info))
                }

                override fun onResolveFailed(info: NsdServiceInfo, error: Int) {
                    result.complete(emptyList())
                }
            },
        )
        return result.await()
    }

    private fun all(info: NsdServiceInfo): List<InetAddress> {
        val many = Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            SdkExtensions.getExtensionVersion(Build.VERSION_CODES.TIRAMISU) >= HOST_ADDRESSES_EXTENSION
        @Suppress("DEPRECATION")
        return if (many) info.hostAddresses else listOfNotNull(info.host)
    }

    private companion object {
        const val TYPE = "_sayl._tcp."
        const val SHORT_ID = 8
        const val WAIT_MS = 6_000L
        const val HOST_ADDRESSES_EXTENSION = 7
    }
}
