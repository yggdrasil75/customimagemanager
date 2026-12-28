package app.cim.family

import android.content.Intent
import android.os.Build
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.darkColorScheme
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import app.cim.family.media.PlayerConnection
import app.cim.family.ui.App
import kotlinx.coroutines.flow.MutableStateFlow

/** @brief A pairing code the app was opened with (the server's QR link), for the setup
 *  screen to fill in; null when none is waiting. */
object PendingPairing {
    val code = MutableStateFlow<String?>(null)
}

/** @brief The one activity; the UI lives in ui/ (AppShell.kt: tabs, back stack, mini player). */
class MainActivity : ComponentActivity() {
    private fun takeLink(intent: Intent?) {
        val data = intent?.data ?: return
        if (data.scheme == "cimfamily" && data.host == "pair") {
            val text = data.toString()
            // quick pairing (?s=...) keeps the whole link; an older server's ?code= the code
            if (PairLink.parse(text)?.quick == true) PendingPairing.code.value = text
            else Crypto.extractPairingCode(text)?.let { PendingPairing.code.value = it }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        takeLink(intent)
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        takeLink(intent)
        val prefs = Prefs.get(this)
        if (prefs.deviceName.isEmpty()) prefs.deviceName = "phone-" + (Build.MODEL ?: "android").lowercase().replace(Regex("[^a-z0-9]+"), "-").trim('-').take(20)
        setContent {
            MaterialTheme(colorScheme = darkColorScheme(primary = Color(0xFF8B8BF5), background = Color(0xFF101014), surface = Color(0xFF17171D))) {
                Surface(Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) { App(prefs) }
            }
        }
    }

    override fun onResume() {
        super.onResume()
        ScreenFirst.touch()
    }

    override fun onUserInteraction() {
        super.onUserInteraction()
        ScreenFirst.touch()
    }

    override fun onDestroy() {
        // The player service keeps playing on its own; drop this UI's controller.
        if (isFinishing) PlayerConnection.release()
        super.onDestroy()
    }
}
