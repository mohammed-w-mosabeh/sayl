package io.github.mohammed_w_mosabeh.sayl.helper.core

import java.io.DataInputStream
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.nio.ByteBuffer

/** The other side does not speak docs/PHONE_PROTOCOL.md. */
class ProtocolException(message: String) : IOException(message)

/** A 4-byte length, a kind, and that many bytes. */
object Frames {
    const val MESSAGE = 0
    private const val DATA = 1
    private const val HEADER = 5
    private const val MAX_MESSAGE = 1 shl 20

    fun write(out: OutputStream, message: ByteArray) {
        if (message.size > MAX_MESSAGE) throw ProtocolException("the message is too large")
        // One write, so one TLS record for a small message.
        out.write(
            ByteBuffer.allocate(HEADER + message.size)
                .putInt(message.size).put(MESSAGE.toByte()).put(message).array(),
        )
        out.flush()
    }

    /** The first `size` bytes of `data`, as a piece of a file. */
    fun writeData(out: OutputStream, data: ByteArray, size: Int) {
        out.write(ByteBuffer.allocate(HEADER + size).putInt(size).put(DATA.toByte()).put(data, 0, size).array())
        out.flush()
    }

    fun read(input: InputStream): ByteArray {
        val data = DataInputStream(input)
        val size = data.readInt()
        val kind = data.readUnsignedByte()
        if (kind != MESSAGE || size !in 0..MAX_MESSAGE) throw ProtocolException("an unknown frame")
        return ByteArray(size).also(data::readFully)
    }
}
