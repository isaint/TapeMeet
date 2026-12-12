package com.tapemeet.app.data.storage

import android.content.Context
import android.content.SharedPreferences
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey
import com.tapemeet.app.data.model.AutoImportConfig
import com.tapemeet.app.data.model.ConnectionConfig
import com.tapemeet.app.data.model.OneDriveSyncRules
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

    fun loadAutoImportConfig(): AutoImportConfig {
        val raw = prefs.getString(KEY_AUTO_IMPORT, null) ?: return AutoImportConfig()
        return runCatching { json.decodeFromString<AutoImportConfig>(raw) }.getOrDefault(AutoImportConfig())
    }

    fun saveAutoImportConfig(config: AutoImportConfig) {
        prefs.edit().putString(KEY_AUTO_IMPORT, json.encodeToString(config)).apply()
    }

    fun loadOneDriveRules(): OneDriveSyncRules {
        val raw = prefs.getString(KEY_ONEDRIVE_RULES, null) ?: return OneDriveSyncRules()
        return runCatching { json.decodeFromString<OneDriveSyncRules>(raw) }.getOrDefault(OneDriveSyncRules())
    }

    fun saveOneDriveRules(rules: OneDriveSyncRules) {
        prefs.edit().putString(KEY_ONEDRIVE_RULES, json.encodeToString(rules)).apply()
    }

    fun loadOneDriveRefreshToken(): String = prefs.getString(KEY_ONEDRIVE_REFRESH, "").orEmpty()

    fun saveOneDriveRefreshToken(token: String) {
        prefs.edit().putString(KEY_ONEDRIVE_REFRESH, token.trim()).apply()
    }

    fun clearOneDriveRefreshToken() {
        prefs.edit().remove(KEY_ONEDRIVE_REFRESH).apply()
    }

    fun hasOneDriveToken(): Boolean = loadOneDriveRefreshToken().isNotBlank()

    private companion object {
        const val KEY_CONFIG = "connection_config_v1"
        const val KEY_API_SECRET = "api_secret_v1"
        const val KEY_AUTO_IMPORT = "auto_import_config_v1"
        const val KEY_ONEDRIVE_RULES = "onedrive_sync_rules_v1"
        const val KEY_ONEDRIVE_REFRESH = "onedrive_refresh_token_v1"
    }
}
