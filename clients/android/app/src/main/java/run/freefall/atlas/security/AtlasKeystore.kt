package run.freefall.atlas.security

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

data class StoredPairing(
    val host: String = "192.168.1.",
    val port: String = "8790",
    val deviceId: String = "",
    val token: String = "",
    val useTls: Boolean = true,
    val certFingerprintSha256: String = "",
)

/**
 * Hardware-backed Android Keystore storage for the paired LAN bearer token.
 *
 * Uses AES-256-GCM with a key stored strictly inside AndroidKeyStore (never
 * exported, never written in plaintext, excluded from cloud/ADB backups via
 * `android:allowBackup="false"`). Zero extra Maven dependencies.
 */
object AtlasKeystore {
    private const val KEYSTORE_PROVIDER = "AndroidKeyStore"
    private const val KEY_ALIAS = "atlas_lan_token_v1"
    private const val PREFS_NAME = "atlas_secure_pairing"
    private const val TRANSFORMATION = "AES/GCM/NoPadding"
    private const val GCM_TAG_BITS = 128

    private const val K_HOST = "host"
    private const val K_PORT = "port"
    private const val K_DEVICE_ID = "device_id"
    private const val K_USE_TLS = "use_tls"
    private const val K_CERT_PIN = "cert_sha256"
    private const val K_TOKEN_CT = "token_ct"
    private const val K_TOKEN_IV = "token_iv"

    private fun getOrCreateKey(): SecretKey {
        val ks = KeyStore.getInstance(KEYSTORE_PROVIDER).apply { load(null) }
        val existing = ks.getKey(KEY_ALIAS, null) as? SecretKey
        if (existing != null) return existing
        val gen = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, KEYSTORE_PROVIDER)
        val spec = KeyGenParameterSpec.Builder(
            KEY_ALIAS,
            KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT,
        )
            .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
            .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
            .setKeySize(256)
            .setRandomizedEncryptionRequired(true)
            .build()
        gen.init(spec)
        return gen.generateKey()
    }

    private fun encrypt(plaintext: String): Pair<String, String> {
        val cipher = Cipher.getInstance(TRANSFORMATION)
        cipher.init(Cipher.ENCRYPT_MODE, getOrCreateKey())
        val ct = cipher.doFinal(plaintext.toByteArray(Charsets.UTF_8))
        return Base64.encodeToString(ct, Base64.NO_WRAP) to
            Base64.encodeToString(cipher.iv, Base64.NO_WRAP)
    }

    private fun decrypt(ctB64: String, ivB64: String): String {
        val ct = Base64.decode(ctB64, Base64.NO_WRAP)
        val iv = Base64.decode(ivB64, Base64.NO_WRAP)
        val cipher = Cipher.getInstance(TRANSFORMATION)
        cipher.init(Cipher.DECRYPT_MODE, getOrCreateKey(), GCMParameterSpec(GCM_TAG_BITS, iv))
        return String(cipher.doFinal(ct), Charsets.UTF_8)
    }

    fun savePairing(context: Context, pairing: StoredPairing) {
        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val editor = prefs.edit()
            .putString(K_HOST, pairing.host.trim())
            .putString(K_PORT, pairing.port.trim())
            .putString(K_DEVICE_ID, pairing.deviceId.trim())
            .putBoolean(K_USE_TLS, pairing.useTls)
            .putString(K_CERT_PIN, pairing.certFingerprintSha256.trim())
        val trimmedToken = pairing.token.trim()
        if (trimmedToken.isNotEmpty()) {
            val (ct, iv) = encrypt(trimmedToken)
            editor.putString(K_TOKEN_CT, ct).putString(K_TOKEN_IV, iv)
        } else {
            editor.remove(K_TOKEN_CT).remove(K_TOKEN_IV)
        }
        editor.apply()
    }

    fun loadPairing(context: Context): StoredPairing {
        val prefs = context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE)
        val ct = prefs.getString(K_TOKEN_CT, null)
        val iv = prefs.getString(K_TOKEN_IV, null)
        val token = if (!ct.isNullOrBlank() && !iv.isNullOrBlank()) {
            runCatching { decrypt(ct, iv) }.getOrDefault("")
        } else {
            ""
        }
        return StoredPairing(
            host = prefs.getString(K_HOST, "192.168.1.") ?: "192.168.1.",
            port = prefs.getString(K_PORT, "8790") ?: "8790",
            deviceId = prefs.getString(K_DEVICE_ID, "") ?: "",
            token = token,
            useTls = prefs.getBoolean(K_USE_TLS, true),
            certFingerprintSha256 = prefs.getString(K_CERT_PIN, "") ?: "",
        )
    }

    fun clearPairing(context: Context) {
        context.getSharedPreferences(PREFS_NAME, Context.MODE_PRIVATE).edit().clear().apply()
        runCatching {
            val ks = KeyStore.getInstance(KEYSTORE_PROVIDER).apply { load(null) }
            if (ks.containsAlias(KEY_ALIAS)) ks.deleteEntry(KEY_ALIAS)
        }
    }
}
