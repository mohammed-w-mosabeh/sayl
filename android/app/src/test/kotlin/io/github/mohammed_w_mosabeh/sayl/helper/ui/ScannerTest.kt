package io.github.mohammed_w_mosabeh.sayl.helper.ui

import com.google.zxing.BarcodeFormat
import com.google.zxing.RGBLuminanceSource
import com.google.zxing.qrcode.QRCodeWriter
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class ScannerTest {
    private val black = 0xff000000.toInt()

    private fun picture(text: String, dark: Int, light: Int): RGBLuminanceSource {
        val matrix = QRCodeWriter().encode(text, BarcodeFormat.QR_CODE, 480, 480)
        return RGBLuminanceSource(480, 480, IntArray(480 * 480) { if (matrix[it % 480, it / 480]) dark else light })
    }

    @Test
    fun `reads a code of the size Sayl shows`() {
        val text = "sayl://pair?v=1&k=${"A".repeat(43)}&c=${"b".repeat(22)}&p=6973&a=192.168.1.5,fd00::1&n=laptop"
        assertEquals(text, readCode(picture(text, black, -1)))
        assertEquals(text, readCode(picture(text, -1, black)))
    }

    @Test
    fun `finds nothing in an empty picture`() {
        assertNull(readCode(RGBLuminanceSource(480, 480, IntArray(480 * 480) { -1 })))
    }
}
