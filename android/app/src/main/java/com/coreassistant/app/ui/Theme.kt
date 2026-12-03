package com.coreassistant.app.ui

import android.os.Build
import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.ColorScheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Shapes
import androidx.compose.material3.Surface
import androidx.compose.material3.Typography
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.dynamicDarkColorScheme
import androidx.compose.material3.dynamicLightColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.coreassistant.app.Prefs

// Brand: a calm indigo with a mint accent; amber is reserved for "needs your decision".
private val Indigo = Color(0xFF7B8CFF)
private val IndigoDeep = Color(0xFF3A4BD6)
private val Mint = Color(0xFF3DD6B0)
private val MintDeep = Color(0xFF0E8C70)
private val Amber = Color(0xFFF5B84B)
private val AmberDeep = Color(0xFF9A6200)

private val Dark = darkColorScheme(
    primary = Indigo, onPrimary = Color(0xFF0B1035),
    primaryContainer = Color(0xFF263070), onPrimaryContainer = Color(0xFFDDE1FF),
    secondary = Mint, onSecondary = Color(0xFF00382B),
    secondaryContainer = Color(0xFF12483C), onSecondaryContainer = Color(0xFFB7F4E2),
    tertiary = Amber, onTertiary = Color(0xFF3F2A00),
    tertiaryContainer = Color(0xFF4A3510), onTertiaryContainer = Color(0xFFFFDDAA),
    background = Color(0xFF0E1015), onBackground = Color(0xFFE4E6EE),
    surface = Color(0xFF0E1015), onSurface = Color(0xFFE4E6EE),
    surfaceVariant = Color(0xFF1C2029), onSurfaceVariant = Color(0xFFB4B9C8),
    surfaceContainerLowest = Color(0xFF0A0C10), surfaceContainerLow = Color(0xFF14171E),
    surfaceContainer = Color(0xFF181B23), surfaceContainerHigh = Color(0xFF1F232D),
    surfaceContainerHighest = Color(0xFF272B36),
    outline = Color(0xFF3A3F4D), outlineVariant = Color(0xFF2A2E39),
    error = Color(0xFFFF8A80), errorContainer = Color(0xFF5C1A17), onErrorContainer = Color(0xFFFFDAD6),
)

private val Light = lightColorScheme(
    primary = IndigoDeep, onPrimary = Color.White,
    primaryContainer = Color(0xFFDFE3FF), onPrimaryContainer = Color(0xFF0E1A6B),
    secondary = MintDeep, onSecondary = Color.White,
    secondaryContainer = Color(0xFFC8F5E7), onSecondaryContainer = Color(0xFF00382B),
    tertiary = AmberDeep, onTertiary = Color.White,
    tertiaryContainer = Color(0xFFFFE7C2), onTertiaryContainer = Color(0xFF3F2A00),
    background = Color(0xFFF7F8FC), onBackground = Color(0xFF15171D),
    surface = Color(0xFFF7F8FC), onSurface = Color(0xFF15171D),
    surfaceVariant = Color(0xFFE9EBF3), onSurfaceVariant = Color(0xFF4A4F5E),
    surfaceContainerLowest = Color.White, surfaceContainerLow = Color(0xFFF1F2F8),
    surfaceContainer = Color(0xFFECEEF5), surfaceContainerHigh = Color(0xFFE6E8F0),
    surfaceContainerHighest = Color(0xFFE0E2EB),
    outline = Color(0xFFC3C7D4), outlineVariant = Color(0xFFDDE0EA),
)

@Immutable
data class Extra(val ok: Color, val warn: Color, val bubbleMine: Color, val onBubbleMine: Color)

val LocalExtra = staticCompositionLocalOf { Extra(Mint, Amber, IndigoDeep, Color.White) }

private val AppShapes = Shapes(
    extraSmall = RoundedCornerShape(8.dp), small = RoundedCornerShape(12.dp),
    medium = RoundedCornerShape(16.dp), large = RoundedCornerShape(22.dp),
    extraLarge = RoundedCornerShape(28.dp),
)

private val Base = Typography()
private val AppType = Base.copy(
    headlineMedium = Base.headlineMedium.copy(fontWeight = FontWeight.SemiBold, letterSpacing = (-0.5).sp),
    headlineSmall = Base.headlineSmall.copy(fontWeight = FontWeight.SemiBold, letterSpacing = (-0.3).sp),
    titleLarge = Base.titleLarge.copy(fontWeight = FontWeight.SemiBold),
    titleMedium = Base.titleMedium.copy(fontWeight = FontWeight.SemiBold),
    bodyLarge = TextStyle(fontSize = 16.sp, lineHeight = 23.sp),
    labelLarge = Base.labelLarge.copy(fontWeight = FontWeight.SemiBold),
)

@Composable
fun AppTheme(content: @Composable () -> Unit) {
    val dark = when (Prefs.theme) { "light" -> false; "dark" -> true; else -> isSystemInDarkTheme() }
    val ctx = LocalContext.current
    val scheme: ColorScheme = when {
        Prefs.dynamicColor && Build.VERSION.SDK_INT >= 31 -> if (dark) dynamicDarkColorScheme(ctx) else dynamicLightColorScheme(ctx)
        dark -> Dark
        else -> Light
    }
    val extra = Extra(
        ok = if (dark) Mint else MintDeep,
        warn = if (dark) Amber else AmberDeep,
        bubbleMine = scheme.primary,
        onBubbleMine = scheme.onPrimary,
    )
    androidx.compose.runtime.CompositionLocalProvider(LocalExtra provides extra) {
        MaterialTheme(colorScheme = scheme, typography = AppType, shapes = AppShapes) {
            Surface(Modifier.fillMaxSize(), color = scheme.background, content = content)
        }
    }
}
