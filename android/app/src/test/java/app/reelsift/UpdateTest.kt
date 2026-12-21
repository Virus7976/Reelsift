package app.reelsift

import app.reelsift.update.SelfUpdate
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class UpdateTest {
    @Test fun newerVersions() {
        assertTrue(SelfUpdate.newer("1.0.1", "1.0.0"))
        assertTrue(SelfUpdate.newer("v1.10.0", "1.9.9"))      // numbers, not text: 10 > 9
        assertTrue(SelfUpdate.newer("2.0", "1.99.99"))
        assertFalse(SelfUpdate.newer("1.0.0", "1.0.0"))
        assertFalse(SelfUpdate.newer("1.0.0", "1.0.1"))
        assertFalse(SelfUpdate.newer("1.0", "1.0.0"))         // a missing part counts as 0
    }

    @Test fun wholeFileIsReused() {
        assertTrue(SelfUpdate.alreadyDownloaded(5000, 5000))
        assertFalse(SelfUpdate.alreadyDownloaded(4000, 5000))  // cut short: download again
        assertFalse(SelfUpdate.alreadyDownloaded(0, 0))        // size unknown: never trust it
    }

    @Test fun uploadSummary() {
        assertTrue(summary(UploadState.Finished(0, 0, 12, false)).first == "Nothing new to send")
        assertTrue(summary(UploadState.Finished(3, 1, 2, false)).second.startsWith("1 could not be sent"))
        assertTrue(summary(UploadState.Finished(0, 0, 0, false, "No computer is set up.")).first == "Not sent")
    }
}
