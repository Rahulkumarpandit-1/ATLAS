package run.freefall.atlas.net

import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import run.freefall.atlas.model.PairedHostConfig
import java.security.MessageDigest
import java.security.SecureRandom
import java.security.cert.CertificateException
import java.security.cert.X509Certificate
import java.util.concurrent.TimeUnit
import javax.net.ssl.SSLContext
import javax.net.ssl.X509TrustManager

/**
 * Authenticated LAN companion HTTP/HTTPS client targeting `src/freefall/server/lan_bridge.py`.
 *
 * Security notes:
 * - Paired bearer token is supplied at runtime from Android Keystore (`AtlasKeystore`).
 * - Defaults to HTTPS (`useTls = true`). For self-signed local bridge certificates, supply
 *   the exact SHA-256 leaf fingerprint (`certFingerprintSha256`) so connections fail CLOSED
 *   on any mismatch — never disables TLS verification unconditionally.
 */
class AtlasLanClient(
    private val hostConfig: PairedHostConfig,
    private val tokenProvider: () -> String,
) {
    private val jsonMedia = "application/json; charset=utf-8".toMediaType()
    private val client: OkHttpClient = buildClient(hostConfig)

    private fun buildClient(cfg: PairedHostConfig): OkHttpClient {
        val builder = OkHttpClient.Builder()
            .connectTimeout(5, TimeUnit.SECONDS)
            .readTimeout(20, TimeUnit.SECONDS)
        val normalizedPin = cfg.certFingerprintSha256.replace(":", "").trim().lowercase()
        if (cfg.useTls && normalizedPin.isNotEmpty()) {
            require(normalizedPin.matches(Regex("^[0-9a-f]{64}$"))) {
                "Certificate SHA-256 pin must be 64 hex characters."
            }
            val trustManager = object : X509TrustManager {
                override fun checkClientTrusted(chain: Array<X509Certificate>, authType: String) = Unit
                override fun checkServerTrusted(chain: Array<X509Certificate>, authType: String) {
                    if (chain.isEmpty()) throw CertificateException("Empty server certificate chain")
                    val digest = MessageDigest.getInstance("SHA-256").digest(chain[0].encoded)
                    val actual = digest.joinToString("") { "%02x".format(it) }
                    if (!actual.equals(normalizedPin, ignoreCase = true)) {
                        throw CertificateException("ATLAS bridge certificate fingerprint mismatch")
                    }
                }
                override fun getAcceptedIssuers(): Array<X509Certificate> = emptyArray()
            }
            val ssl = SSLContext.getInstance("TLS").apply {
                init(null, arrayOf(trustManager), SecureRandom())
            }
            builder.sslSocketFactory(ssl.socketFactory, trustManager)
            // Verify pinned leaf certificate directly even for LAN IPs without DNS SANs.
            builder.hostnameVerifier { _, session ->
                val leaf = session.peerCertificates.firstOrNull() as? X509Certificate ?: return@hostnameVerifier false
                val digest = MessageDigest.getInstance("SHA-256").digest(leaf.encoded)
                val actual = digest.joinToString("") { "%02x".format(it) }
                actual.equals(normalizedPin, ignoreCase = true)
            }
        }
        return builder.build()
    }

    private fun baseUrl(): String {
        val cleanHost = hostConfig.host.trim()
        require(cleanHost.isNotEmpty()) { "Host address is required" }
        val scheme = if (hostConfig.useTls) "https" else "http"
        return "$scheme://$cleanHost:${hostConfig.port}"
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
