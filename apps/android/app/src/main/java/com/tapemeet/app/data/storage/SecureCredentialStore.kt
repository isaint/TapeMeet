package com.tapemeet.app.data.storage

import android.content.Context
import android.content.SharedPreferences
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey
import com.tapemeet.app.data.model.ConnectionConfig
import kotlinx.serialization.encodeToString
import kotlinx.serialization.json.Json

/**
 * Stores API keys / tokens inside Android Keystore-backed [EncryptedSharedPreferences].
 * Non-secret endpoints and model picks are serialized separately; secrets are never logged
 * or exported in meeting JSON/Markdown files.
 */
class SecureCredentialStore(context: Context) {

    private val json = Json { ignoreUnknownKeys = true; encodeDefaults = true }

    private val prefs: SharedPreferences by lazy {
        runCatching {
            val masterKey = MasterKey.Builder(context)
                .setKeyScheme(MasterKey.KeyScheme.AES256_GCM)
                .build()
            EncryptedSharedPreferences.create(
                context,
                "tapemeet_secure_prefs",
                masterKey,
                EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
                EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM,
            )
        }.getOrElse {
            // Fallback only for unit tests or devices without Keystore hardware
            context.getSharedPreferences("tapemeet_fallback_prefs", Context.MODE_PRIVATE)
        }
    }

    fun loadConfig(): ConnectionConfig {
        val raw = prefs.getString(KEY_CONFIG, null) ?: return ConnectionConfig()
        return runCatching { json.decodeFromString<ConnectionConfig>(raw) }.getOrDefault(ConnectionConfig())
    }

    fun saveConfig(config: ConnectionConfig) {
        prefs.edit().putString(KEY_CONFIG, json.encodeToString(config)).apply()
    }

    fun loadApiKey(): String = prefs.getString(KEY_API_SECRET, "").orEmpty()

    fun saveApiKey(secret: String) {
        prefs.edit().putString(KEY_API_SECRET, secret.trim()).apply()
    }

    fun clearApiKey() {
        prefs.edit().remove(KEY_API_SECRET).apply()
    }

    fun hasApiKey(): Boolean = loadApiKey().isNotBlank()

    private companion object {
        const val KEY_CONFIG = "connection_config_v1"
        const val KEY_API_SECRET = "api_secret_v1"
    }
}
