package io.github.mohammed_w_mosabeh.sayl.helper.phone

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import io.github.mohammed_w_mosabeh.sayl.helper.R
import io.github.mohammed_w_mosabeh.sayl.helper.core.Download
import io.github.mohammed_w_mosabeh.sayl.helper.ui.MainActivity

object Notifications {
    const val SERVICE_ID = 1
    private const val LINE = "line"
    private const val DONE = "done"

    fun createChannels(context: Context) {
        context.getSystemService(NotificationManager::class.java).createNotificationChannels(
            listOf(
                NotificationChannel(LINE, context.getString(R.string.channel_line), NotificationManager.IMPORTANCE_LOW),
                NotificationChannel(DONE, context.getString(R.string.channel_done), NotificationManager.IMPORTANCE_DEFAULT),
            ),
        )
    }

    fun allowed(context: Context) = Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU ||
        context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED

    fun line(context: Context, text: String, stop: PendingIntent): Notification =
        builder(context, LINE)
            .setContentTitle(context.getString(R.string.app_name))
            .setContentText(text)
            .setOngoing(true)
            .addAction(Notification.Action.Builder(null, context.getString(R.string.stop), stop).build())
            .build()

    fun finished(context: Context, download: Download) {
        if (!allowed(context)) return
        val title = if (download.status == "completed") R.string.notify_completed else R.string.notify_failed
        val notification = builder(context, DONE)
            .setContentTitle(context.getString(title))
            .setContentText(download.name)
            .setAutoCancel(true)
            .build()
        context.getSystemService(NotificationManager::class.java).notify(download.id, 0, notification)
    }

    private fun builder(context: Context, channel: String) = Notification.Builder(context, channel)
        .setSmallIcon(R.drawable.ic_notification)
        .setContentIntent(
            PendingIntent.getActivity(
                context,
                0,
                Intent(context, MainActivity::class.java),
                PendingIntent.FLAG_IMMUTABLE,
            ),
        )
}
