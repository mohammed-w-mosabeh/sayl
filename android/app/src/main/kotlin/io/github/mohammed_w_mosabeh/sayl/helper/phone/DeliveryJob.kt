package io.github.mohammed_w_mosabeh.sayl.helper.phone

import android.app.job.JobInfo
import android.app.job.JobParameters
import android.app.job.JobScheduler
import android.app.job.JobService
import android.content.ComponentName
import android.content.Context
import io.github.mohammed_w_mosabeh.sayl.helper.SaylApp
import io.github.mohammed_w_mosabeh.sayl.helper.core.SharedLink
import io.github.mohammed_w_mosabeh.sayl.helper.core.Status
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull

/** Every 15 minutes, while something is open: delivers links that waited for the computer, and
 * notices downloads that ended meanwhile. */
class DeliveryJob : JobService() {
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    private var holding = false
    private val app get() = application as SaylApp

    override fun onStartJob(parameters: JobParameters): Boolean {
        holding = true
        app.hold()
        scope.launch {
            withTimeoutOrNull(LONGEST_MS) {
                app.client.state.first { state ->
                    state.status in setOf(Status.UNPAIRED, Status.REMOVED, Status.OUTDATED) ||
                        (state.status == Status.ONLINE && state.links.none { it.status == SharedLink.PENDING })
                }
                delay(SETTLE_MS) // The queue follows, with what ended.
            }
            letGo()
            jobFinished(parameters, false)
        }
        return true
    }

    override fun onStopJob(parameters: JobParameters): Boolean {
        scope.cancel()
        letGo()
        return false // It is periodic: the next time comes by itself.
    }

    private fun letGo() {
        if (holding) {
            holding = false
            app.release()
        }
    }

    companion object {
        private const val ID = 1
        private const val EVERY_MS = 15 * 60 * 1000L
        private const val LONGEST_MS = 40_000L
        private const val SETTLE_MS = 2_000L

        fun plan(context: Context, needed: Boolean) {
            val scheduler = context.getSystemService(JobScheduler::class.java)
            val planned = scheduler.getPendingJob(ID) != null
            if (!needed) {
                if (planned) scheduler.cancel(ID)
            } else if (!planned) {
                scheduler.schedule(
                    JobInfo.Builder(ID, ComponentName(context, DeliveryJob::class.java))
                        .setPeriodic(EVERY_MS)
                        .setRequiredNetworkType(JobInfo.NETWORK_TYPE_ANY)
                        .setPersisted(true)
                        .build(),
                )
            }
        }
    }
}
