package app.reelsift

import android.app.Application
import app.reelsift.update.SelfUpdate

class ReelsiftApp : Application() {
    /** Looks for a newer Reelsift on GitHub each time the app comes to the front (at most every 12 hours). */
    lateinit var updates: SelfUpdate
        private set

    override fun onCreate() {
        super.onCreate()
        updates = SelfUpdate(this)
    }
}
