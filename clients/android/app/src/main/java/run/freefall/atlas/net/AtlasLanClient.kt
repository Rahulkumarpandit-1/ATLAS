package run.freefall.atlas.net

import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import run.freefall.atlas.model.PairedHostConfig
import java.util.concurrent.TimeUnit

/**
 * Authenticated LAN companion HTTP client targeting `src/freefall/server/lan_bridge.py`.
 *
 * Security notes:
 * - Paired bearer token must be passed in from Android Keystore at runtime (never hardcoded).
 * - Designed strictly for local Wi-Fi companion communication with explicit Windows host approval.
 */
class AtlasLanClient(
    private val hostConfig: PairedHostConfig,
    private val tokenProvider: () -> String,
) {
    private val jsonMedia = "application/json; charset=utf-8".toMediaType()
    private val client = OkHttpClient.Builder()
        .connectTimeout(5, TimeUnit.SECONDS)
        .readTimeout(20, TimeUnit.SECONDS)
        .build()

    private fun baseUrl(): String {
        val cleanHost = hostConfig.host.trim()
        require(cleanHost.isNotEmpty()) { "Host address is required" }
        return "http://$cleanHost:${hostConfig.port}"
    }

    private fun Request.Builder.withDeviceAuth(): Request.Builder {
        val token = tokenProvider().trim()
        if (hostConfig.deviceId.isNotBlank()) {
            header("X-Atlas-Device-Id", hostConfig.deviceId)
        }
        if (token.isNotBlank()) {
            header("Authorization", "Bearer $token")
        }
        return this
    }

    fun ping(): JSONObject {
        val req = Request.Builder().url("${baseUrl()}/lan/ping").get().build()
        client.newCall(req).execute().use { resp ->
            val body = resp.body?.string().orEmpty()
            check(resp.isSuccessful) { "Ping failed (${resp.code}): $body" }
            return JSONObject(body)
        }
    }

    fun requestPairing(code: String, deviceName: String): JSONObject {
        val payload = JSONObject()
            .put("code", code.trim())
            .put("device_name", deviceName.trim())
            .put("platform", "android")
        val req = Request.Builder()
            .url("${baseUrl()}/lan/pair")
            .post(payload.toString().toRequestBody(jsonMedia))
            .build()
        client.newCall(req).execute().use { resp ->
            val body = resp.body?.string().orEmpty()
            check(resp.isSuccessful) { "Pairing failed (${resp.code}): $body" }
            return JSONObject(body)
        }
    }

    fun status(): JSONObject {
        val req = Request.Builder()
            .url("${baseUrl()}/lan/status")
            .withDeviceAuth()
            .get()
            .build()
        client.newCall(req).execute().use { resp ->
            val body = resp.body?.string().orEmpty()
            check(resp.isSuccessful) { "Status failed (${resp.code}): $body" }
            return JSONObject(body)
        }
    }

    fun sendCommand(text: String): JSONObject {
        val payload = JSONObject().put("text", text.trim())
        val req = Request.Builder()
            .url("${baseUrl()}/lan/command")
            .withDeviceAuth()
            .post(payload.toString().toRequestBody(jsonMedia))
            .build()
        client.newCall(req).execute().use { resp ->
            val body = resp.body?.string().orEmpty()
            check(resp.isSuccessful) { "Command failed (${resp.code}): $body" }
            return JSONObject(body)
        }
    }

    fun cancelActive(): JSONObject {
        val req = Request.Builder()
            .url("${baseUrl()}/lan/cancel")
            .withDeviceAuth()
            .post("{}".toRequestBody(jsonMedia))
            .build()
        client.newCall(req).execute().use { resp ->
            val body = resp.body?.string().orEmpty()
            check(resp.isSuccessful) { "Cancel failed (${resp.code}): $body" }
            return JSONObject(body)
        }
    }

    fun alerts(): JSONObject {
        val req = Request.Builder()
            .url("${baseUrl()}/lan/alerts")
            .withDeviceAuth()
            .get()
            .build()
        client.newCall(req).execute().use { resp ->
            val body = resp.body?.string().orEmpty()
            check(resp.isSuccessful) { "Alerts failed (${resp.code}): $body" }
            return JSONObject(body)
        }
    }

    fun answerApproval(approved: Boolean): JSONObject {
        val payload = JSONObject().put("approved", approved)
        val req = Request.Builder()
            .url("${baseUrl()}/lan/approval")
            .withDeviceAuth()
            .post(payload.toString().toRequestBody(jsonMedia))
            .build()
        client.newCall(req).execute().use { resp ->
            val body = resp.body?.string().orEmpty()
            check(resp.isSuccessful) { "Approval failed (${resp.code}): $body" }
            return JSONObject(body)
        }
    }
}
