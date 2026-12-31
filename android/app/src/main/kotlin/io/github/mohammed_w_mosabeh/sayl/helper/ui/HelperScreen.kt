package io.github.mohammed_w_mosabeh.sayl.helper.ui

import android.Manifest
import android.content.pm.PackageManager
import android.os.Build
import android.text.format.Formatter
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListScope
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clipToBounds
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import io.github.mohammed_w_mosabeh.sayl.helper.R
import io.github.mohammed_w_mosabeh.sayl.helper.core.Download
import io.github.mohammed_w_mosabeh.sayl.helper.core.LendSettings
import io.github.mohammed_w_mosabeh.sayl.helper.core.LendStatus
import io.github.mohammed_w_mosabeh.sayl.helper.core.LinkClient
import io.github.mohammed_w_mosabeh.sayl.helper.core.LinkState
import io.github.mohammed_w_mosabeh.sayl.helper.core.PairingException
import io.github.mohammed_w_mosabeh.sayl.helper.core.PairingLink
import io.github.mohammed_w_mosabeh.sayl.helper.core.SharedLink
import io.github.mohammed_w_mosabeh.sayl.helper.core.Status
import io.github.mohammed_w_mosabeh.sayl.helper.core.WrongComputerException
import io.github.mohammed_w_mosabeh.sayl.helper.phone.Notifications
import kotlinx.coroutines.launch
import java.io.IOException

/** What the screen can ask for. A test passes its own. */
class Actions(
    val pair: () -> Unit = {},
    val unpair: () -> Unit = {},
    val pause: (Download) -> Unit = {},
    val resume: (Download) -> Unit = {},
    val drop: (SharedLink) -> Unit = {},
    val lend: (LendSettings) -> Unit = {},
)

@Composable
fun HelperScreen(client: LinkClient, offered: String?, onOfferSeen: () -> Unit) {
    val state by client.state.collectAsState()
    val scope = rememberCoroutineScope()
    var scanning by rememberSaveable { mutableStateOf(false) }
    var asking by remember { mutableStateOf<PairingLink?>(null) }
    var problem by rememberSaveable { mutableStateOf<Int?>(null) }
    var busy by remember { mutableStateOf(false) }

    fun offer(text: String) {
        val link = PairingLink.parse(text)
        problem = if (link == null) R.string.code_wrong else null
        asking = link
    }
    LaunchedEffect(offered) {
        if (offered != null) {
            scanning = true
            offer(offered)
            onOfferSeen()
        }
    }

    Surface(Modifier.fillMaxSize()) {
        if (state.status == Status.UNPAIRED || scanning) {
            BackHandler(enabled = state.status != Status.UNPAIRED) { scanning = false }
            PairScreen(problem, cameraOn = asking == null, onCode = ::offer) {
                problem = null
                asking = it
            }
        } else {
            HomeScreen(
                state,
                Actions(
                    pair = {
                        problem = null
                        scanning = true
                    },
                    unpair = { scope.launch { client.unpair() } },
                    pause = { scope.launch { client.pause(it.id) } },
                    resume = { scope.launch { client.resume(it.id) } },
                    drop = { scope.launch { client.drop(it.id) } },
                    lend = { scope.launch { client.lend(it) } },
                ),
            )
        }
    }
    asking?.let { link ->
        ConfirmPairing(link.name, state.computer, busy, onDismiss = { asking = null }) {
            busy = true
            scope.launch {
                problem = try {
                    client.pair(link)
                    scanning = false
                    null
                } catch (error: IOException) {
                    explain(error)
                }
                busy = false
                asking = null
            }
        }
    }
}

private fun explain(error: IOException): Int = when {
    error is WrongComputerException -> R.string.fail_other
    error is PairingException && error.code == "pairing_refused" -> R.string.fail_refused
    error is PairingException -> R.string.fail_version
    else -> R.string.fail_reach
}

@Composable
fun ConfirmPairing(name: String, replaces: String, busy: Boolean, onDismiss: () -> Unit, onConfirm: () -> Unit) {
    AlertDialog(
        onDismissRequest = { if (!busy) onDismiss() },
        title = { Text(stringResource(R.string.confirm_title, name)) },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(stringResource(R.string.confirm_text))
                if (replaces.isNotEmpty()) Text(stringResource(R.string.confirm_replace, replaces))
            }
        },
        confirmButton = {
            Button(onConfirm, Modifier.testTag("confirm"), enabled = !busy) {
                Text(stringResource(if (busy) R.string.pairing else R.string.pair))
            }
        },
        dismissButton = { TextButton(onDismiss, enabled = !busy) { Text(stringResource(R.string.cancel)) } },
    )
}

@Composable
fun PairScreen(problem: Int?, cameraOn: Boolean, onCode: (String) -> Unit, onFound: (PairingLink) -> Unit) {
    val context = LocalContext.current
    var camera by rememberSaveable { mutableStateOf(false) }
    var denied by rememberSaveable { mutableStateOf(false) }
    var text by rememberSaveable { mutableStateOf("") }
    val ask = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {
        camera = it
        denied = !it
    }
    LazyColumn(
        Modifier.fillMaxSize().safeDrawingPadding(),
        contentPadding = PaddingValues(24.dp),
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        item {
            Text(stringResource(R.string.pair_title), style = MaterialTheme.typography.headlineSmall)
        }
        item { Text(stringResource(R.string.pair_help)) }
        problem?.let {
            item { Text(stringResource(it), Modifier.testTag("problem"), color = MaterialTheme.colorScheme.error) }
        }
        item {
            if (camera && cameraOn) {
                Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                    Text(stringResource(R.string.scan_help))
                    Scanner(Modifier.fillMaxWidth().aspectRatio(1f).clipToBounds(), onFound)
                }
            } else {
                Button(
                    onClick = {
                        val allowed = context.checkSelfPermission(Manifest.permission.CAMERA)
                        if (allowed == PackageManager.PERMISSION_GRANTED) camera = true else ask.launch(Manifest.permission.CAMERA)
                    },
                    modifier = Modifier.fillMaxWidth(),
                ) { Text(stringResource(R.string.scan)) }
            }
        }
        if (denied) item { Text(stringResource(R.string.camera_denied), color = MaterialTheme.colorScheme.error) }
        item {
            OutlinedTextField(
                value = text,
                onValueChange = { text = it.take(PairingLink.MAX_LENGTH) },
                label = { Text(stringResource(R.string.code_label)) },
                singleLine = true,
                modifier = Modifier.fillMaxWidth().testTag("code"),
            )
        }
        item {
            OutlinedButton({ onCode(text) }, Modifier.testTag("use-code"), enabled = text.isNotBlank()) {
                Text(stringResource(R.string.pair))
            }
        }
    }
}

@Composable
fun HomeScreen(state: LinkState, actions: Actions) {
    var leaving by rememberSaveable { mutableStateOf(false) }
    val links = state.links.filter { it.status in OPEN_LINKS }.asReversed()
    LazyColumn(
        Modifier.fillMaxSize().safeDrawingPadding(),
        contentPadding = PaddingValues(16.dp),
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        item { ComputerCard(state, actions.pair) { leaving = true } }
        item { NotificationCard() }
        item { LendCard(state.lending, actions.lend) }
        if (links.isNotEmpty()) {
            title(R.string.your_links)
            items(links, key = { "link-${it.id}" }) { LinkRow(it, actions.drop) }
        }
        title(R.string.downloads)
        if (state.downloads.isEmpty()) item { Text(stringResource(R.string.no_downloads)) }
        items(state.downloads, key = { "download-${it.id}" }) {
            DownloadRow(it, state.status == Status.ONLINE, actions)
        }
    }
    if (leaving) {
        AlertDialog(
            onDismissRequest = { leaving = false },
            title = { Text(stringResource(R.string.unpair_title)) },
            text = { Text(stringResource(R.string.unpair_text)) },
            confirmButton = {
                Button(
                    onClick = {
                        leaving = false
                        actions.unpair()
                    },
                    modifier = Modifier.testTag("confirm-unpair"),
                ) { Text(stringResource(R.string.unpair)) }
            },
            dismissButton = { TextButton({ leaving = false }) { Text(stringResource(R.string.cancel)) } },
        )
    }
}

private val OPEN_LINKS = setOf(SharedLink.PENDING, SharedLink.WAITING, SharedLink.REFUSED)

private fun LazyListScope.title(text: Int) = item {
    Text(stringResource(text), Modifier.padding(top = 8.dp), style = MaterialTheme.typography.titleMedium)
}

@Composable
private fun ComputerCard(state: LinkState, onPair: () -> Unit, onUnpair: () -> Unit) {
    val text = when (state.status) {
        Status.ONLINE -> R.string.state_online
        Status.CONNECTING -> R.string.state_connecting
        Status.REMOVED -> R.string.state_removed
        Status.OUTDATED -> R.string.state_outdated
        Status.OFFLINE, Status.UNPAIRED -> R.string.state_offline
    }
    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(state.computer, style = MaterialTheme.typography.titleLarge)
            Text(stringResource(text), Modifier.testTag("status"))
            if (state.status == Status.ONLINE) {
                Text(
                    stringResource(if (state.autoStart) R.string.auto_on else R.string.auto_off),
                    style = MaterialTheme.typography.bodySmall,
                )
            }
            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                if (state.status == Status.REMOVED) Button(onPair) { Text(stringResource(R.string.pair)) }
                TextButton(onUnpair, Modifier.testTag("unpair")) { Text(stringResource(R.string.unpair)) }
            }
        }
    }
}

@Composable
private fun NotificationCard() {
    val context = LocalContext.current
    var allowed by remember { mutableStateOf(Notifications.allowed(context)) }
    val ask = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { allowed = it }
    if (allowed || Build.VERSION.SDK_INT < Build.VERSION_CODES.TIRAMISU) return
    Row(
        Modifier.fillMaxWidth(),
        horizontalArrangement = Arrangement.SpaceBetween,
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(stringResource(R.string.notify_title), Modifier.weight(1f))
        TextButton({ ask.launch(Manifest.permission.POST_NOTIFICATIONS) }) {
            Text(stringResource(R.string.notify_allow))
        }
    }
}

private const val MB = 1024L * 1024

@Composable
private fun LendCard(status: LendStatus, onChange: (LendSettings) -> Unit) {
    val context = LocalContext.current
    val settings = status.settings
    val text = when (status.state) {
        "ok" -> R.string.lend_ok
        "no_network" -> R.string.lend_no_network
        "roaming" -> R.string.lend_roaming
        "saver" -> R.string.lend_saver
        "battery" -> R.string.lend_battery
        "hot" -> R.string.lend_hot
        "quota" -> R.string.lend_quota
        else -> R.string.lend_off
    }
    Card(Modifier.fillMaxWidth()) {
        Column(Modifier.padding(16.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Toggle(R.string.lend_title, settings.on, "lend") { onChange(settings.copy(on = it)) }
            Text(stringResource(text), Modifier.testTag("lend-state"), style = MaterialTheme.typography.bodySmall)
            if (settings.on) {
                Text(
                    stringResource(
                        R.string.lend_used,
                        Formatter.formatShortFileSize(context, status.usedToday),
                        Formatter.formatShortFileSize(context, status.usedThisMonth),
                    ),
                    style = MaterialTheme.typography.bodySmall,
                )
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    Limit(R.string.lend_daily, settings.daily, Modifier.weight(1f).testTag("lend-daily")) {
                        onChange(settings.copy(daily = it))
                    }
                    Limit(R.string.lend_monthly, settings.monthly, Modifier.weight(1f).testTag("lend-monthly")) {
                        onChange(settings.copy(monthly = it))
                    }
                }
                Toggle(R.string.lend_allow_roaming, settings.roaming, "lend-roaming") {
                    onChange(settings.copy(roaming = it))
                }
            }
        }
    }
}

@Composable
private fun Toggle(label: Int, checked: Boolean, tag: String, onChange: (Boolean) -> Unit) {
    Row(
        Modifier.fillMaxWidth().toggleable(checked, role = Role.Switch, onValueChange = onChange).testTag(tag),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Text(stringResource(label), Modifier.weight(1f))
        Switch(checked, onCheckedChange = null)
    }
}

/** Megabytes. What is typed counts at once, and an empty field allows nothing. */
@Composable
private fun Limit(label: Int, bytes: Long, modifier: Modifier, onChange: (Long) -> Unit) {
    var text by rememberSaveable { mutableStateOf((bytes / MB).toString()) }
    OutlinedTextField(
        value = text,
        onValueChange = { typed ->
            text = typed.filter(Char::isDigit).take(7)
            onChange((text.toLongOrNull() ?: 0) * MB)
        },
        label = { Text(stringResource(label)) },
        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
        singleLine = true,
        modifier = modifier,
    )
}

@Composable
private fun LinkRow(link: SharedLink, onDrop: (SharedLink) -> Unit) {
    val text = when (link.status) {
        SharedLink.PENDING -> R.string.link_pending
        SharedLink.WAITING -> R.string.link_waiting
        else -> R.string.link_refused
    }
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) {
            Text(link.url, maxLines = 1, overflow = TextOverflow.Ellipsis)
            Text(stringResource(text), style = MaterialTheme.typography.bodySmall)
        }
        // One the computer already has is answered there.
        if (link.status != SharedLink.WAITING) {
            TextButton({ onDrop(link) }) { Text(stringResource(R.string.link_drop)) }
        }
    }
}

@Composable
private fun DownloadRow(download: Download, online: Boolean, actions: Actions) {
    val context = LocalContext.current
    val status = when (download.status) {
        "active" -> R.string.status_active
        "paused" -> R.string.status_paused
        "completed" -> R.string.status_completed
        "failed" -> R.string.status_failed
        "needs_refresh" -> R.string.status_refresh
        "canceled" -> R.string.status_canceled
        else -> R.string.status_queued
    }
    val details = buildList {
        add(stringResource(status))
        if (download.total > 0) add(Formatter.formatShortFileSize(context, download.total))
        if (download.status == "active" && download.speed > 0) {
            add(stringResource(R.string.speed, Formatter.formatShortFileSize(context, download.speed)))
        }
    }.joinToString(" · ")
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
            Text(download.name, maxLines = 1, overflow = TextOverflow.Ellipsis)
            if (!download.finished && download.total > 0) {
                LinearProgressIndicator(
                    progress = { (download.done.toFloat() / download.total).coerceIn(0f, 1f) },
                    modifier = Modifier.fillMaxWidth(),
                )
            }
            Text(details, style = MaterialTheme.typography.bodySmall)
        }
        if (online && download.canPause) {
            TextButton({ actions.pause(download) }) { Text(stringResource(R.string.pause)) }
        }
        if (online && download.canResume) {
            TextButton({ actions.resume(download) }) { Text(stringResource(R.string.resume)) }
        }
    }
}
