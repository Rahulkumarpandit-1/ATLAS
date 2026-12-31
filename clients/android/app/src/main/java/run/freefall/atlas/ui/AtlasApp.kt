package run.freefall.atlas.ui

import android.content.Context
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.material3.Button
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilterChip
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import run.freefall.atlas.model.ChatEntry
import run.freefall.atlas.model.ConnectionMode
import run.freefall.atlas.model.PairedHostConfig
import run.freefall.atlas.model.TaskItem
import run.freefall.atlas.model.TaskState
import run.freefall.atlas.net.AtlasLanClient
import run.freefall.atlas.security.AtlasKeystore
import run.freefall.atlas.security.StoredPairing

private val AtlasDarkColors = darkColorScheme()

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AtlasApp(context: Context? = null) {
    val scope = rememberCoroutineScope()
    var tab by remember { mutableStateOf(0) }
    var mode by remember { mutableStateOf(ConnectionMode.DISCONNECTED) }
    var input by remember { mutableStateOf("") }
    var nextId by remember { mutableStateOf(1L) }

    var hostIp by remember { mutableStateOf("192.168.1.") }
    var hostPort by remember { mutableStateOf("8790") }
    var pairingCode by remember { mutableStateOf("") }
    var deviceId by remember { mutableStateOf("") }
    // Encrypted inside Android Keystore via AtlasKeystore (AES-256-GCM).
    var deviceToken by remember { mutableStateOf("") }
    var useTls by remember { mutableStateOf(true) }
    var certPin by remember { mutableStateOf("") }
    var statusNote by remember { mutableStateOf("Not paired yet.") }
    var pendingSummary by remember { mutableStateOf<String?>(null) }

    LaunchedEffect(context) {
        if (context != null) {
            val saved = withContext(Dispatchers.IO) { AtlasKeystore.loadPairing(context) }
            hostIp = saved.host
            hostPort = saved.port
            deviceId = saved.deviceId
            deviceToken = saved.token
            useTls = saved.useTls
            certPin = saved.certFingerprintSha256
            if (saved.deviceId.isNotBlank() && saved.token.isNotBlank()) {
                statusNote = "Loaded encrypted pairing from Android Keystore."
            }
        }
    }

    val messages = remember { mutableStateListOf<ChatEntry>() }
    val tasks = remember { mutableStateListOf<TaskItem>() }
    val alerts = remember { mutableStateListOf<String>() }

    fun lanClient(): AtlasLanClient {
        val portNum = hostPort.toIntOrNull() ?: 8790
        return AtlasLanClient(
            PairedHostConfig(
                host = hostIp.trim(),
                port = portNum,
                certFingerprintSha256 = certPin.trim(),
                deviceId = deviceId.trim(),
                useTls = useTls,
            ),
            tokenProvider = { deviceToken },
        )
    }

    MaterialTheme(colorScheme = AtlasDarkColors) {
        Scaffold(
            topBar = {
                TopAppBar(
                    title = { Text("ATLAS · ${mode.label}") },
                    actions = {
                        if (mode == ConnectionMode.REMOTE_WINDOWS) {
                            OutlinedButton(
                                onClick = {
                                    scope.launch {
                                        runCatching { withContext(Dispatchers.IO) { lanClient().cancelActive() } }
                                            .onSuccess { statusNote = "Cancel signal sent." }
                                            .onFailure { statusNote = "Cancel failed: ${it.message}" }
                                    }
                                }
                            ) { Text("Cancel") }
                        }
                    },
                )
            },
            bottomBar = {
                NavigationBar {
                    NavigationBarItem(selected = tab == 0, onClick = { tab = 0 }, icon = {}, label = { Text("Assistant") })
                    NavigationBarItem(selected = tab == 1, onClick = { tab = 1 }, icon = {}, label = { Text("Alerts") })
                    NavigationBarItem(selected = tab == 2, onClick = { tab = 2 }, icon = {}, label = { Text("Pairing") })
                }
            },
        ) { padding ->
            Column(
                modifier = Modifier
                    .fillMaxSize()
                    .padding(padding)
                    .padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    ConnectionMode.entries.forEach { candidate ->
                        FilterChip(
                            selected = mode == candidate,
                            onClick = { mode = candidate },
                            label = { Text(candidate.label) },
                        )
                    }
                }

                pendingSummary?.let { summary ->
                    Surface(tonalElevation = 6.dp) {
                        Column(Modifier.fillMaxWidth().padding(12.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            Text("Approval Needed: $summary")
                            Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                                Button(onClick = {
                                    scope.launch {
                                        runCatching { withContext(Dispatchers.IO) { lanClient().answerApproval(true) } }
                                            .onSuccess {
                                                pendingSummary = null
                                                statusNote = "Approved remotely."
                                            }
                                            .onFailure { statusNote = "Approve failed: ${it.message}" }
                                    }
                                }) { Text("Approve") }
                                OutlinedButton(onClick = {
                                    scope.launch {
                                        runCatching { withContext(Dispatchers.IO) { lanClient().answerApproval(false) } }
                                            .onSuccess {
                                                pendingSummary = null
                                                statusNote = "Denied remotely."
                                            }
                                            .onFailure { statusNote = "Deny failed: ${it.message}" }
                                    }
                                }) { Text("Deny") }
                            }
                        }
                    }
                }

                when (tab) {
                    0 -> {
                        LazyColumn(
                            modifier = Modifier.weight(1f),
                            verticalArrangement = Arrangement.spacedBy(8.dp),
                        ) {
                            items(messages, key = { it.id }) { entry ->
                                Surface(tonalElevation = if (entry.fromUser) 4.dp else 1.dp) {
                                    Text(
                                        text = "${if (entry.fromUser) "You" else "ATLAS"} [${entry.mode.label}]: ${entry.text}",
                                        modifier = Modifier.fillMaxWidth().padding(12.dp),
                                    )
                                }
                            }
                        }
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            OutlinedTextField(
                                value = input,
                                onValueChange = { input = it },
                                modifier = Modifier.weight(1f),
                                placeholder = { Text("Send command to PC…") },
                                singleLine = true,
                            )
                            Button(
                                onClick = {
                                    val trimmed = input.trim()
                                    if (trimmed.isNotEmpty()) {
                                        val id = nextId++
                                        messages.add(ChatEntry(id, true, trimmed, mode))
                                        input = ""
                                        if (mode == ConnectionMode.REMOTE_WINDOWS) {
                                            scope.launch {
                                                runCatching { withContext(Dispatchers.IO) { lanClient().sendCommand(trimmed) } }
                                                    .onSuccess { resp ->
                                                        val reply = resp.optString("reply", "Done.")
                                                        val st = resp.optJSONObject("task")?.optString("state") ?: "COMPLETED"
                                                        messages.add(ChatEntry(nextId++, false, reply, mode))
                                                        tasks.add(TaskItem(id, trimmed, runCatching { TaskState.valueOf(st) }.getOrDefault(TaskState.COMPLETED), mode, reply))
                                                    }
                                                    .onFailure { err ->
                                                        val msg = "Remote error: ${err.message}"
                                                        messages.add(ChatEntry(nextId++, false, msg, mode))
                                                        tasks.add(TaskItem(id, trimmed, TaskState.FAILED, mode, msg))
                                                    }
                                            }
                                        } else {
                                            messages.add(ChatEntry(nextId++, false, "Switch to Remote Windows after pairing to control your PC.", mode))
                                        }
                                    }
                                }
                            ) { Text("Send") }
                        }
                    }

                    1 -> {
                        Button(onClick = {
                            scope.launch {
                                runCatching { withContext(Dispatchers.IO) { lanClient().alerts() } }
                                    .onSuccess { resp ->
                                        alerts.clear()
                                        val arr = resp.optJSONArray("alerts")
                                        if (arr != null) {
                                            for (i in 0 until arr.length()) {
                                                val item = arr.getJSONObject(i)
                                                alerts.add("[${item.optString("severity").uppercase()}] ${item.optString("title")}: ${item.optString("detail")}")
                                            }
                                        }
                                        val pa = resp.optJSONObject("pending_approval")
                                        pendingSummary = pa?.optString("summary")
                                        statusNote = "Refreshed alerts (${alerts.size})."
                                    }
                                    .onFailure { statusNote = "Alert refresh failed: ${it.message}" }
                            }
                        }) { Text("Refresh Alerts from PC") }
                        Text(statusNote, style = MaterialTheme.typography.bodySmall)
                        LazyColumn(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            items(alerts) { line ->
                                Surface(tonalElevation = 2.dp) {
                                    Text(line, modifier = Modifier.fillMaxWidth().padding(12.dp))
                                }
                            }
                        }
                    }

                    2 -> {
                        OutlinedTextField(value = hostIp, onValueChange = { hostIp = it }, label = { Text("PC LAN IP") }, modifier = Modifier.fillMaxWidth(), singleLine = true)
                        OutlinedTextField(value = hostPort, onValueChange = { hostPort = it }, label = { Text("Bridge Port") }, modifier = Modifier.fillMaxWidth(), singleLine = true)
                        OutlinedTextField(value = pairingCode, onValueChange = { pairingCode = it }, label = { Text("6-Digit Pairing Code") }, modifier = Modifier.fillMaxWidth(), singleLine = true)
                        Button(onClick = {
                            scope.launch {
                                runCatching { withContext(Dispatchers.IO) { lanClient().requestPairing(pairingCode, "Android Phone") } }
                                    .onSuccess { statusNote = "Pairing requested — approve it in ATLAS Devices tab on Windows." }
                                    .onFailure { statusNote = "Pair error: ${it.message}" }
                            }
                        }) { Text("Request Pairing") }
                        OutlinedTextField(value = deviceId, onValueChange = { deviceId = it }, label = { Text("Paired Device ID") }, modifier = Modifier.fillMaxWidth(), singleLine = true)
                        OutlinedTextField(value = deviceToken, onValueChange = { deviceToken = it }, label = { Text("Device Bearer Token (stored in Keystore)") }, modifier = Modifier.fillMaxWidth(), singleLine = true)
                        Row(
                            modifier = Modifier.fillMaxWidth(),
                            horizontalArrangement = Arrangement.SpaceBetween,
                            verticalAlignment = Alignment.CenterVertically,
                        ) {
                            Text("Require HTTPS (TLS)")
                            Switch(checked = useTls, onCheckedChange = { useTls = it })
                        }
                        if (useTls) {
                            OutlinedTextField(value = certPin, onValueChange = { certPin = it }, label = { Text("Server Cert SHA-256 Pin (for self-signed LAN TLS)") }, modifier = Modifier.fillMaxWidth(), singleLine = true)
                        }
                        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                            Button(onClick = {
                                scope.launch {
                                    runCatching { withContext(Dispatchers.IO) { lanClient().status() } }
                                        .onSuccess {
                                            if (context != null) {
                                                withContext(Dispatchers.IO) {
                                                    AtlasKeystore.savePairing(
                                                        context,
                                                        StoredPairing(hostIp, hostPort, deviceId, deviceToken, useTls, certPin),
                                                    )
                                                }
                                            }
                                            mode = ConnectionMode.REMOTE_WINDOWS
                                            statusNote = "Connected & saved in Keystore: PC state=${it.optString("assistant_state")}"
                                        }
                                        .onFailure { statusNote = "Connect error: ${it.message}" }
                                }
                            }) { Text("Connect & Save") }
                            OutlinedButton(onClick = {
                                scope.launch {
                                    if (context != null) {
                                        withContext(Dispatchers.IO) { AtlasKeystore.clearPairing(context) }
                                    }
                                    deviceId = ""
                                    deviceToken = ""
                                    certPin = ""
                                    mode = ConnectionMode.DISCONNECTED
                                    statusNote = "Cleared Keystore pairing."
                                }
                            }) { Text("Forget") }
                        }
                        Text(statusNote, style = MaterialTheme.typography.bodySmall)
                    }
                }
            }
        }
    }
}
