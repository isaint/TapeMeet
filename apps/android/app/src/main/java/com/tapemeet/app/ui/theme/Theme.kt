package com.tapemeet.app.ui.theme

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.sp

// TapeMeet Material 3 semantic palette derived directly from the cassette speech-bubble logo.
val TapeViolet = Color(0xFF5B3DB8)
val TapeVioletDark = Color(0xFF4C30A3)
val TapeVioletDeep = Color(0xFF21124A)
val TapeVioletSoft = Color(0xFFEEE9FC)
val TapeVioletLight = Color(0xFFA78BFA)
val TapeTeal = Color(0xFF14B8A6)
val TapeTealBright = Color(0xFF2DD4BF)
val TapeAmber = Color(0xFFF59E0B)
val TapeSky = Color(0xFF6EACFC)
val TapeDanger = Color(0xFFDC2626)

/** 6-slot speaker palette aligned with `packages/contracts/design-tokens-v1.json`. */
val SpeakerColorsLight = listOf(
    Color(0xFF14B8A6), // 0 Teal
    Color(0xFF3B82F6), // 1 Sky
    Color(0xFFD97706), // 2 Amber
    Color(0xFF7C3AED), // 3 Violet
    Color(0xFFE11D48), // 4 Rose
    Color(0xFF059669), // 5 Mint
)

val SpeakerColorsDark = listOf(
    Color(0xFF2DD4BF), // 0 Teal
    Color(0xFF7AA8FF), // 1 Sky
    Color(0xFFFFB020), // 2 Amber
    Color(0xFFA78BFA), // 3 Violet
    Color(0xFFFB7185), // 4 Rose
    Color(0xFF34D399), // 5 Mint
)

private val LightColors = lightColorScheme(
    primary = TapeViolet,
    onPrimary = Color.White,
    primaryContainer = TapeVioletSoft,
    onPrimaryContainer = TapeVioletDeep,
    secondary = TapeTeal,
    onSecondary = Color.White,
    secondaryContainer = Color(0xFFE6FAF7),
    onSecondaryContainer = Color(0xFF064E47),
    tertiary = TapeAmber,
    onTertiary = Color.White,
    background = Color(0xFFF7F6FA),
    onBackground = Color(0xFF19142B),
    surface = Color.White,
    onSurface = Color(0xFF19142B),
    surfaceVariant = Color(0xFFF1EEF8),
    onSurfaceVariant = Color(0xFF5B556E),
    outline = Color(0xFFE4E0EE),
    error = TapeDanger,
    onError = Color.White,
)

private val DarkColors = darkColorScheme(
    primary = TapeVioletLight,
    onPrimary = Color(0xFF1E1145),
    primaryContainer = Color(0xFF35206E),
    onPrimaryContainer = Color(0xFFEEE9FC),
    secondary = TapeTealBright,
    onSecondary = Color(0xFF042F2E),
    secondaryContainer = Color(0xFF11423F),
    onSecondaryContainer = Color(0xFFCCFBF1),
    tertiary = Color(0xFFFBBF24),
    onTertiary = Color(0xFF451A03),
    background = Color(0xFF120E21), // Avoid pure #000000 OLED smear
    onBackground = Color(0xFFF4F2FA),
    surface = Color(0xFF1B1530),
    onSurface = Color(0xFFF4F2FA),
    surfaceVariant = Color(0xFF261F40),
    onSurfaceVariant = Color(0xFFB5AEC9),
    outline = Color(0xFF3B3259),
    error = Color(0xFFF87171),
    onError = Color(0xFF450A0A),
)

private val TapeMeetTypography = Typography(
    displaySmall = TextStyle(fontSize = 36.sp, lineHeight = 44.sp, fontWeight = FontWeight.Bold, fontFeatureSettings = "tnum"),
    headlineMedium = TextStyle(fontSize = 24.sp, lineHeight = 32.sp, fontWeight = FontWeight.Bold),
    titleLarge = TextStyle(fontSize = 20.sp, lineHeight = 28.sp, fontWeight = FontWeight.Bold),
    titleMedium = TextStyle(fontSize = 16.sp, lineHeight = 24.sp, fontWeight = FontWeight.SemiBold),
    titleSmall = TextStyle(fontSize = 14.sp, lineHeight = 20.sp, fontWeight = FontWeight.SemiBold),
    bodyLarge = TextStyle(fontSize = 16.sp, lineHeight = 24.sp, fontWeight = FontWeight.Normal),
    bodyMedium = TextStyle(fontSize = 14.sp, lineHeight = 21.sp, fontWeight = FontWeight.Normal),
    labelLarge = TextStyle(fontSize = 14.sp, lineHeight = 20.sp, fontWeight = FontWeight.SemiBold),
    labelMedium = TextStyle(fontSize = 12.sp, lineHeight = 16.sp, fontWeight = FontWeight.Medium),
)

@Composable
fun TapeMeetTheme(
    darkTheme: Boolean = isSystemInDarkTheme(),
    content: @Composable () -> Unit,
) {
    MaterialTheme(
        colorScheme = if (darkTheme) DarkColors else LightColors,
        typography = TapeMeetTypography,
        content = content,
    )
}
