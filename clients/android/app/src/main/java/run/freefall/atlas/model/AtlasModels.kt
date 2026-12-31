package run.freefall.atlas.model

/** Execution target shown clearly in the UI at all times. */
enum class ConnectionMode(val label: String) {
    LOCAL_PHONE("Local Phone"),
    REMOTE_WINDOWS("Remote Windows"),
    DISCONNECTED("Disconnected"),
}

/** Matches Python brain src/freefall/tasks/state.py 8-state lifecycle. */
enum class TaskState {
    IDLE,
    PLANNING,
    WAITING_FOR_APPROVAL,
    EXECUTING,
    VERIFYING,
    COMPLETED,
    FAILED,
    CANCELLED,
}

data class ChatEntry(
    val id: Long,
    val fromUser: Boolean,
    val text: String,
    val mode: ConnectionMode,
)

data class TaskItem(
    val taskId: Long,
    val description: String,
    val state: TaskState,
    val target: ConnectionMode,
    val result: String = "",
)

/** Host endpoint metadata (tokens belong strictly in Android Keystore, never here). */
data class PairedHostConfig(
    val host: String = "",
    val port: Int = 8790,
    val certFingerprintSha256: String = "",
    val deviceId: String = "",
    val useTls: Boolean = true,
)
