package io.github.mohammed_w_mosabeh.sayl.helper.core

import org.json.JSONArray
import org.json.JSONObject
import java.io.ByteArrayOutputStream
import java.io.Closeable
import java.io.DataInputStream
import java.io.File
import java.io.IOException
import java.net.InetAddress
import java.security.KeyStore
import java.security.PrivateKey
import java.security.cert.X509Certificate
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import javax.net.ssl.KeyManagerFactory
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLServerSocket
import javax.net.ssl.SSLSocket
import javax.net.ssl.TrustManager
import javax.net.ssl.X509TrustManager
import kotlin.concurrent.thread

/** A key and certificate like the ones both sides make. keytool comes with every JDK. */
class TestKey(folder: File, name: String) {
    private val file = File(folder, "$name.p12")
    val store: KeyStore

    init {
        val tool = File(System.getProperty("java.home"), "bin/keytool").path
        val command = listOf(
            tool, "-genkeypair", "-alias", "k", "-keyalg", "EC", "-groupname", "secp256r1", "-dname", "CN=$name",
            "-validity", "3650", "-storetype", "PKCS12", "-storepass", PASSWORD, "-keystore", file.path,
        )
        val process = ProcessBuilder(command).redirectErrorStream(true).start()
        val output = process.inputStream.bufferedReader().readText()
        check(process.waitFor() == 0) { output }
        store = file.inputStream().use { KeyStore.getInstance("PKCS12").apply { load(it, PASSWORD.toCharArray()) } }
    }

    val certificate get() = store.getCertificate("k") as X509Certificate
    val identity get() = Identity(store.getKey("k", PASSWORD.toCharArray()) as PrivateKey, certificate)
    val pin get() = pinOf(certificate.publicKey)

    companion object {
        const val PASSWORD = "only for tests"
    }
}

/** The computer's side of the protocol, as small as the tests allow. */
class FakeComputer(private val key: TestKey, var trusted: X509Certificate?) : Closeable {
    private val server: SSLServerSocket
    private val sockets = mutableListOf<SSLSocket>()
    val heard = LinkedBlockingQueue<JSONObject>()
    val port get() = server.localPort

    /** What came as data, on any line. */
    val files = ByteArrayOutputStream()

    /** What to answer to each message; nothing for null. */
    @Volatile
    var answer: (JSONObject) -> JSONObject? = { message ->
        when (message.getString("type")) {
            "hello" -> welcome()
            "ping" -> JSONObject().put("type", "pong")
            "add" -> added(message, "waiting")
            else -> null
        }
    }

    init {
        val keys = KeyManagerFactory.getInstance(KeyManagerFactory.getDefaultAlgorithm())
        keys.init(key.store, TestKey.PASSWORD.toCharArray())
        val trust = object : X509TrustManager {
            override fun checkClientTrusted(chain: Array<X509Certificate>, type: String) {
                if (chain.first() != trusted) throw java.security.cert.CertificateException("unknown phone")
            }
            override fun checkServerTrusted(chain: Array<X509Certificate>, type: String) = error("a server")
            override fun getAcceptedIssuers() = emptyArray<X509Certificate>()
        }
        val context = SSLContext.getInstance("TLSv1.3")
        context.init(keys.keyManagers, arrayOf<TrustManager>(trust), null)
        server = context.serverSocketFactory.createServerSocket(0, 5, InetAddress.getLoopbackAddress()) as SSLServerSocket
        server.wantClientAuth = true
        thread(isDaemon = true) {
            while (true) {
                val socket = try {
                    server.accept() as SSLSocket
                } catch (_: IOException) {
                    break
                }
                synchronized(sockets) { sockets.add(socket) }
                thread(isDaemon = true) { serve(socket) }
            }
        }
    }

    private fun serve(socket: SSLSocket) = try {
        while (true) {
            val header = DataInputStream(socket.inputStream)
            val size = header.readInt()
            val kind = header.readUnsignedByte()
            val frame = ByteArray(size).also(header::readFully)
            if (kind == 1) {
                synchronized(files) { files.write(frame) }
                continue
            }
            val message = JSONObject(frame.decodeToString())
            heard.add(message)
            answer(message)?.let { say(socket, it) }
        }
    } catch (_: IOException) {
        socket.close()
    }

    private fun say(socket: SSLSocket, message: JSONObject) =
        synchronized(socket) { Frames.write(socket.outputStream, message.toString().encodeToByteArray()) }

    fun push(message: JSONObject) = say(synchronized(sockets) { sockets.last() }, message)

    fun hangUp() = synchronized(sockets) { sockets.forEach { it.close() } }

    fun next(type: String): JSONObject {
        while (true) {
            val message = checkNotNull(heard.poll(WAIT_S, TimeUnit.SECONDS)) { "no $type came" }
            if (message.getString("type") == type) return message
        }
    }

    fun welcome(name: String = "PC"): JSONObject = JSONObject().put("type", "welcome").put("v", 1)
        .put("name", name).put("addresses", JSONArray()).put("port", port).put("auto_start", true)

    fun added(message: JSONObject, status: String): JSONObject = JSONObject().put("type", "added").put(
        "links",
        JSONArray(
            message.getJSONArray("links").objects().map { JSONObject().put("id", it.getString("id")).put("status", status) },
        ),
    )

    override fun close() {
        server.close()
        hangUp()
    }

    private companion object {
        const val WAIT_S = 10L
    }
}
