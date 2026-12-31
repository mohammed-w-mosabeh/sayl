package io.github.mohammed_w_mosabeh.sayl.helper.core

import java.io.Closeable
import java.io.IOException
import java.net.InetSocketAddress
import java.net.Socket
import java.net.SocketTimeoutException
import java.security.MessageDigest
import java.security.Principal
import java.security.PrivateKey
import java.security.PublicKey
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import java.util.Base64
import javax.net.SocketFactory
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLEngine
import javax.net.ssl.SSLSocket
import javax.net.ssl.X509ExtendedKeyManager
import javax.net.ssl.X509TrustManager

/** This phone's key. On a phone it never leaves the keystore: `key` is only a handle. */
class Identity(val key: PrivateKey, val certificate: X509Certificate)

/** The SHA-256 of a public key, as Sayl writes it in the QR code. */
fun pinOf(key: PublicKey): String =
    Base64.getUrlEncoder().withoutPadding().encodeToString(MessageDigest.getInstance("SHA-256").digest(key.encoded))

/** The computer answered, but with another key than the paired one. */
class WrongComputerException : IOException("another computer answered")

/** The paired computer answered, and broke off when it saw our key. Or the network did. */
class UnwelcomeException(cause: IOException) : IOException(cause)

/** One encrypted line to the paired computer, for messages both ways. Blocking. */
class Connection private constructor(private val socket: SSLSocket) : Closeable {
    private val input = socket.inputStream.buffered()
    private val output = socket.outputStream
    private val writing = Any()

    fun send(message: ByteArray) = synchronized(writing) { Frames.write(output, message) }

    fun sendData(data: ByteArray, size: Int) = synchronized(writing) { Frames.writeData(output, data, size) }

    /** The next message, or null for one this version does not know. */
    fun receive(): Incoming? = Incoming.parse(Frames.read(input))

    override fun close() = socket.close()

    companion object {
        private const val CONNECT_MS = 4_000
        private const val HANDSHAKE_MS = 10_000

        /** Pings go out every 30 s and are answered, so this much silence means the line is dead. */
        private const val SILENCE_MS = 75_000

        /** `identity` is null only for pairing, when the computer does not know our key yet. */
        fun open(
            address: String,
            port: Int,
            pin: String,
            identity: Identity?,
            sockets: SocketFactory = SocketFactory.getDefault(),
        ): Connection {
            val trust = PinnedKey(pin)
            val context = SSLContext.getInstance("TLSv1.3")
            context.init(identity?.let { arrayOf(OwnKey(it)) } ?: emptyArray(), arrayOf(trust), null)
            val plain: Socket = sockets.createSocket()
            try {
                plain.connect(InetSocketAddress(address, port), CONNECT_MS)
                plain.tcpNoDelay = true
                plain.soTimeout = HANDSHAKE_MS
                val socket = context.socketFactory.createSocket(plain, address, port, true) as SSLSocket
                socket.enabledProtocols = arrayOf("TLSv1.3")
                try {
                    socket.startHandshake()
                } catch (error: IOException) {
                    throw when {
                        trust.mismatch -> WrongComputerException()
                        trust.matched && error !is SocketTimeoutException -> UnwelcomeException(error)
                        else -> error
                    }
                }
                socket.soTimeout = SILENCE_MS
                return Connection(socket)
            } catch (error: IOException) {
                plain.close()
                throw error
            }
        }
    }
}

/**
 * Trusts one public key and nothing else: no authority, no host name and no date can stand in for
 * it. This is stricter than the usual check, which would accept any of a hundred authorities.
 */
@Suppress("CustomX509TrustManager")
private class PinnedKey(private val pin: String) : X509TrustManager {
    @Volatile
    var mismatch = false
        private set

    @Volatile
    var matched = false
        private set

    override fun checkServerTrusted(chain: Array<X509Certificate>?, authType: String?) {
        val seen = chain?.firstOrNull()?.let { pinOf(it.publicKey) }.orEmpty()
        if (!MessageDigest.isEqual(seen.encodeToByteArray(), pin.encodeToByteArray())) {
            mismatch = true
            throw CertificateException("not the paired computer")
        }
        matched = true
    }

    override fun checkClientTrusted(chain: Array<X509Certificate>?, authType: String?): Unit =
        throw CertificateException("this side never accepts connections")

    override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
}

/** Shows our certificate whatever the computer asks for: it knows us by the key, not an issuer. */
private class OwnKey(private val identity: Identity) : X509ExtendedKeyManager() {
    override fun chooseClientAlias(types: Array<String>?, issuers: Array<Principal>?, socket: Socket?) = ALIAS

    override fun chooseEngineClientAlias(types: Array<String>?, issuers: Array<Principal>?, engine: SSLEngine?) = ALIAS

    override fun getClientAliases(type: String?, issuers: Array<Principal>?) = arrayOf(ALIAS)

    override fun getCertificateChain(alias: String?) = arrayOf(identity.certificate)

    override fun getPrivateKey(alias: String?) = identity.key

    override fun chooseServerAlias(type: String?, issuers: Array<Principal>?, socket: Socket?): String? = null

    override fun getServerAliases(type: String?, issuers: Array<Principal>?): Array<String>? = null

    private companion object {
        const val ALIAS = "phone"
    }
}
