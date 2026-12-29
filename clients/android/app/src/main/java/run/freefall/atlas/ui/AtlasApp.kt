package run.freefall.atlas.ui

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
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.darkColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import run.freefall.atlas.model.ChatEntry
import run.freefall.atlas.model.ConnectionMode
import run.freefall.atlas.model.TaskItem
import run.freefall.atlas.model.TaskState

private val AtlasDarkColors = darkColorScheme()

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun AtlasApp() {
    var tab by remember { mutableStateOf(0) }
    var mode by remember { mutableStateOf(ConnectionMode.DISCONNECTED) }
    var listening by remember { mutableStateOf(false) }
    var input by remember { mutableStateOf("") }
    var nextId by remember { mutableStateOf(1L) }

    val messages = remember { mutableStateListOf<ChatEntry>() }
    val tasks = remember { mutableStateListOf<TaskItem>() }

    MaterialTheme(colorScheme = AtlasDarkColors) {
        Scaffold(
            topBar = {
                TopAppBar(
                    title = { Text("ATLAS · ${mode.label}") },
                    actions = {
                        if (listening) {
                            OutlinedButton(onClick = { listening = false }) { Text("Stop Mic") }
                        }
                    },
                )
            },
            bottomBar = {
                NavigationBar {
                    NavigationBarItem(selected = tab == 0, onClick = { tab = 0 }, icon = {}, label = { Text("Assistant") })
                    NavigationBarItem(selected = tab == 1, onClick = { tab = 1 }, icon = {}, label = { Text("Tasks") })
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
                            OutlinedButton(onClick = { listening = !listening }) {
                                Text(if (listening) "Listening" else "Mic")
                            }
                            OutlinedTextField(
                                value = input,
                                onValueChange = { input = it },
                                modifier = Modifier.weight(1f),
                                placeholder = { Text("Type command…") },
                                singleLine = true,
                            )
                            Button(
                                onClick = {
                                    val trimmed = input.trim()
                                    if (trimmed.isNotEmpty()) {
                                        val id = nextId++
                                        messages.add(ChatEntry(id, true, trimmed, mode))
                                        tasks.add(
                                            TaskItem(
                                                taskId = id,
                                                description = trimmed,
                                                state = if (mode == ConnectionMode.DISCONNECTED) TaskState.FAILED else TaskState.IDLE,
                                                target = mode,
                                                result = if (mode == ConnectionMode.DISCONNECTED) "No paired Windows host connected." else "Queued (scaffold — transport not wired yet).",
                                            )
                                        )
                                        input = ""
                                    }
                                }
                            ) {
                                Text("Send")
                            }
                        }
                    }

                    1 -> {
                        LazyColumn(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                            items(tasks, key = { it.taskId }) { task ->
                                Surface(tonalElevation = 2.dp) {
                                    Column(Modifier.fillMaxWidth().padding(12.dp)) {
                                        Text("#${task.taskId} ${task.description} — ${task.state.name}")
                                        Text(task.result, style = MaterialTheme.typography.bodySmall)
                                    }
                                }
                            }
                        }
                    }

                    2 -> {
                        Text("Remote Windows pairing uses a 6-digit one-time code approved explicitly on your Windows PC over LAN wss://.")
                        Text("Android Keystore token storage and OkHttp WebSocket client will be wired once Android SDK/adb is installed on D:\\dev\\android.")
                    }
                }
            }
        }
    }
}
