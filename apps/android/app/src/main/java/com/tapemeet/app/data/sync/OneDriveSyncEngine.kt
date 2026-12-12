package com.tapemeet.app.data.sync

import com.tapemeet.app.data.model.OneDriveSyncRules
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonPrimitive
import okhttp3.FormBody
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import java.io.File
import java.io.IOException
import java.io.RandomAccessFile
import java.util.concurrent.TimeUnit

/**
 * OAuth 2.0 Device Code authentication for personal Microsoft accounts (OneDrive AppFolder).
 * Requires zero Azure Portal setup for end users; refresh tokens are stored solely in Keystore.
 */
class OneDriveDeviceAuth(
    private val clientId: String = OneDriveSyncRules.DEFAULT_GRAPH_CLIENT_ID,
    private val authority: String = "https://login.microsoftonline.com/consumers",
    private val http: OkHttpClient = OkHttpClient.Builder().callTimeout(30, TimeUnit.SECONDS).build(),
    private val nowMs: () -> Long = System::currentTimeMillis,
) {
    private val json = Json { ignoreUnknownKeys = true; isLenient = true }

    data class DeviceCodePrompt(
        val userCode: String,
        val verificationUri: String,
        val deviceCode: String,
        val intervalSec: Int,
        val expiresAtMs: Long,
    )

    data class TokenBundle(
        val accessToken: String,
        val refreshToken: String,
        val expiresAtMs: Long,
    )

    @Volatile
    private var cached: TokenBundle? = null

    suspend fun requestDeviceCode(): DeviceCodePrompt {
        val obj = postForm(
            "$authority/oauth2/v2.0/devicecode",
            FormBody.Builder()
                .add("client_id", clientId.ifBlank { OneDriveSyncRules.DEFAULT_GRAPH_CLIENT_ID })
                .add("scope", SCOPE)
                .build(),
        )
        return DeviceCodePrompt(
            userCode = obj.str("user_code") ?: throw IOException("未返回设备验证码"),
            verificationUri = obj.str("verification_uri") ?: "https://microsoft.com/devicelogin",
            deviceCode = obj.str("device_code") ?: throw IOException("未返回 device_code"),
            intervalSec = obj["interval"]?.jsonPrimitive?.intOrNull ?: 5,
            expiresAtMs = nowMs() + (obj["expires_in"]?.jsonPrimitive?.intOrNull ?: 900) * 1000L,
        )
    }

    suspend fun pollForTokens(prompt: DeviceCodePrompt): TokenBundle {
        var interval = prompt.intervalSec
        val cid = clientId.ifBlank { OneDriveSyncRules.DEFAULT_GRAPH_CLIENT_ID }
        while (nowMs() < prompt.expiresAtMs) {
            delay(interval * 1000L)
            val obj = runCatching {
                postForm(
                    "$authority/oauth2/v2.0/token",
                    FormBody.Builder()
                        .add("grant_type", "urn:ietf:params:oauth:grant-type:device_code")
                        .add("client_id", cid)
                        .add("device_code", prompt.deviceCode)
                        .build(),
                    allowError = true,
                )
            }.getOrNull()
            when (obj?.str("error")) {
                null -> if (obj != null) return parseTokens(obj, null).also { cached = it }
                "authorization_pending" -> Unit
                "slow_down" -> interval += 5
                else -> throw IOException(obj.str("error_description") ?: obj.str("error") ?: "登录失败")
            }
        }
        throw IOException("验证码已过期，请重新获取")
    }

    suspend fun accessToken(refreshToken: String, onRotated: (String) -> Unit): String {
        cached?.takeIf { it.expiresAtMs - 120_000L > nowMs() }?.let { return it.accessToken }
        if (refreshToken.isBlank()) throw IOException("尚未绑定 OneDrive")
        val cid = clientId.ifBlank { OneDriveSyncRules.DEFAULT_GRAPH_CLIENT_ID }
        val obj = postForm(
            "$authority/oauth2/v2.0/token",
            FormBody.Builder()
                .add("grant_type", "refresh_token")
                .add("client_id", cid)
                .add("refresh_token", refreshToken)
                .add("scope", SCOPE)
                .build(),
        )
        val bundle = parseTokens(obj, refreshToken)
        cached = bundle
        if (bundle.refreshToken != refreshToken) onRotated(bundle.refreshToken)
        return bundle.accessToken
    }

    private fun parseTokens(obj: JsonObject, fallbackRefresh: String?) = TokenBundle(
        accessToken = obj.str("access_token") ?: throw IOException("响应缺少 access_token"),
        refreshToken = obj.str("refresh_token") ?: fallbackRefresh ?: throw IOException("响应缺少 refresh_token"),
        expiresAtMs = nowMs() + (obj["expires_in"]?.jsonPrimitive?.intOrNull ?: 3600) * 1000L,
    )

    private suspend fun postForm(url: String, body: FormBody, allowError: Boolean = false): JsonObject =
        withContext(Dispatchers.IO) {
            http.newCall(Request.Builder().url(url).post(body).build()).execute().use { resp ->
                val raw = resp.body?.string().orEmpty()
                val obj = runCatching { json.parseToJsonElement(raw) as JsonObject }.getOrNull()
                    ?: throw IOException("授权服务返回 HTTP ${resp.code}")
                if (!resp.isSuccessful && !allowError) {
                    throw IOException(obj.str("error_description")?.lineSequence()?.first() ?: "授权失败（HTTP ${resp.code}）")
                }
                obj
            }
        }

    private fun JsonObject.str(key: String): String? = this[key]?.jsonPrimitive?.contentOrNull

    companion object {
        const val SCOPE = "Files.ReadWrite.AppFolder offline_access"
    }
}

/**
 * Microsoft Graph OneDrive AppFolder uploader with automatic chunked resumable upload sessions
 * for files >= 4 MB (audio recordings). Strips `Authorization` header on upload-session chunk PUTs
 * per Microsoft Graph security guidance.
 */
class OneDriveGraphClient(
    private val tokenProvider: suspend () -> String,
    private val baseUrl: String = "https://graph.microsoft.com/v1.0/me/drive/special/approot",
    private val http: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(20, TimeUnit.SECONDS)
        .readTimeout(120, TimeUnit.SECONDS)
        .writeTimeout(300, TimeUnit.SECONDS)
        .build(),
) {
    private val json = Json { ignoreUnknownKeys = true; isLenient = true }
    private val octet = "application/octet-stream".toMediaType()
    private val jsonMedia = "application/json; charset=utf-8".toMediaType()

    internal fun itemUrl(remotePath: String, suffix: String = ""): String {
        val segments = remotePath.trim('/').split('/').filter { it.isNotEmpty() }
        if (segments.isEmpty()) return baseUrl + suffix
        val encoded = segments.joinToString("/") { seg ->
            "https://x/".toHttpUrl().newBuilder().addPathSegment(seg).build().encodedPathSegments.last()
        }
        return "$baseUrl:/$encoded" + if (suffix.isEmpty()) "" else ":$suffix"
    }

    suspend fun uploadFile(remotePath: String, file: File) = withContext(Dispatchers.IO) {
        if (!file.isFile) return@withContext
        val length = file.length()
        if (length < SIMPLE_UPLOAD_LIMIT) {
            val token = tokenProvider()
            val req = Request.Builder()
                .url(itemUrl(remotePath, "/content"))
                .header("Authorization", "Bearer $token")
                .put(file.readBytes().toRequestBody(octet))
                .build()
            http.newCall(req).execute().use { resp ->
                if (!resp.isSuccessful) throw IOException("OneDrive 上传失败 (${resp.code}): $remotePath")
            }
        } else {
            uploadChunked(remotePath, file, length)
        }
    }

    private suspend fun uploadChunked(remotePath: String, file: File, totalLength: Long) {
        val token = tokenProvider()
        val sessionBody = """{"item":{"@microsoft.graph.conflictBehavior":"replace"}}""".toRequestBody(jsonMedia)
        val uploadUrl = http.newCall(
            Request.Builder()
                .url(itemUrl(remotePath, "/createUploadSession"))
                .header("Authorization", "Bearer $token")
                .post(sessionBody)
                .build()
        ).execute().use { resp ->
            val raw = resp.body?.string().orEmpty()
            if (!resp.isSuccessful) throw IOException("无法创建 OneDrive 分片会话 (${resp.code})")
            (json.parseToJsonElement(raw) as JsonObject)["uploadUrl"]?.jsonPrimitive?.contentOrNull
                ?: throw IOException("OneDrive 未返回 uploadUrl")
        }

        // Chunk size must be a multiple of 320 KiB; use 5 MiB (16 * 320 KiB = 5,242,880 bytes).
        val chunkSize = 16 * 320 * 1024
        val buffer = ByteArray(chunkSize)
        RandomAccessFile(file, "r").use { raf ->
            var offset = 0L
            while (offset < totalLength) {
                val toRead = minOf(chunkSize.toLong(), totalLength - offset).toInt()
                raf.seek(offset)
                raf.readFully(buffer, 0, toRead)
                val endByte = offset + toRead - 1
                // Crucially do NOT send Authorization header to pre-authenticated uploadUrl host
                val chunkReq = Request.Builder()
                    .url(uploadUrl)
                    .header("Content-Range", "bytes $offset-$endByte/$totalLength")
                    .put(buffer.toRequestBody(octet, 0, toRead))
                    .build()
                http.newCall(chunkReq).execute().use { resp ->
                    if (!resp.isSuccessful && resp.code != 202) {
                        throw IOException("OneDrive 分片上传失败 (${resp.code}) at $offset")
                    }
                }
                offset += toRead
            }
        }
    }

    companion object {
        const val SIMPLE_UPLOAD_LIMIT = 4L * 1024 * 1024
    }
}
