package io.github.mohammed_w_mosabeh.sayl.helper.ui

import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageProxy
import androidx.camera.view.LifecycleCameraController
import androidx.camera.view.PreviewView
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.viewinterop.AndroidView
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.google.zxing.BinaryBitmap
import com.google.zxing.LuminanceSource
import com.google.zxing.PlanarYUVLuminanceSource
import com.google.zxing.ReaderException
import com.google.zxing.common.HybridBinarizer
import com.google.zxing.qrcode.QRCodeReader
import io.github.mohammed_w_mosabeh.sayl.helper.core.PairingLink
import java.util.concurrent.Executors

/** The camera, until it sees one of Sayl's codes. Other codes are ignored. */
@Composable
fun Scanner(modifier: Modifier = Modifier, onFound: (PairingLink) -> Unit) {
    val context = LocalContext.current
    val owner = LocalLifecycleOwner.current
    val found by rememberUpdatedState(onFound)
    val controller = remember { LifecycleCameraController(context) }
    DisposableEffect(owner) {
        val worker = Executors.newSingleThreadExecutor()
        controller.setEnabledUseCases(LifecycleCameraController.IMAGE_ANALYSIS)
        controller.imageAnalysisBackpressureStrategy = ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST
        controller.setImageAnalysisAnalyzer(worker) { image ->
            val link = image.use { readCode(it.luminance()) }?.let(PairingLink::parse)
            if (link != null) context.mainExecutor.execute { found(link) }
        }
        controller.bindToLifecycle(owner)
        onDispose {
            controller.unbind()
            worker.shutdown()
        }
    }
    AndroidView(
        factory = { PreviewView(it).apply { this.controller = controller } },
        modifier = modifier,
    )
}

private fun ImageProxy.luminance(): LuminanceSource {
    val plane = planes[0]
    val bytes = ByteArray(plane.buffer.remaining()).also(plane.buffer::get)
    // The last row may end before the stride does.
    val rows = minOf(height, (bytes.size + plane.rowStride - width) / plane.rowStride)
    return PlanarYUVLuminanceSource(bytes, plane.rowStride, rows, 0, 0, width, rows, false)
}

/** The text of the QR code in a picture, dark on light or the other way round. */
fun readCode(picture: LuminanceSource): String? =
    listOf(picture, picture.invert()).firstNotNullOfOrNull { source ->
        try {
            QRCodeReader().decode(BinaryBitmap(HybridBinarizer(source))).text
        } catch (_: ReaderException) {
            null
        }
    }
