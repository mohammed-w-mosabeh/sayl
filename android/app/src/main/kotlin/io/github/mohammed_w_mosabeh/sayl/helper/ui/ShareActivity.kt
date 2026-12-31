package io.github.mohammed_w_mosabeh.sayl.helper.ui

import android.app.Activity
import android.content.Intent
import android.os.Bundle
import android.widget.Toast
import io.github.mohammed_w_mosabeh.sayl.helper.R
import io.github.mohammed_w_mosabeh.sayl.helper.SaylApp
import io.github.mohammed_w_mosabeh.sayl.helper.core.Status
import io.github.mohammed_w_mosabeh.sayl.helper.core.linksIn
import io.github.mohammed_w_mosabeh.sayl.helper.phone.LineService
import kotlinx.coroutines.launch

/** "Send to Sayl" in every app's share sheet. Shows nothing of its own but a short note. */
class ShareActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val app = application as SaylApp
        val links = linksIn(sharedText())
        if (savedInstanceState != null || links.isEmpty()) {
            if (savedInstanceState == null) note(getString(R.string.share_none))
            finish()
            return
        }
        app.scope.launch {
            app.client.share(links)
            if (app.client.state.value.status == Status.UNPAIRED) {
                note(getString(R.string.share_unpaired))
                startActivity(
                    Intent(this@ShareActivity, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
                )
            } else {
                LineService.start(this@ShareActivity)
                note(resources.getQuantityString(R.plurals.share_sent, links.size, links.size))
            }
            finish()
        }
    }

    private fun sharedText(): String {
        val many = intent.getCharSequenceArrayListExtra(Intent.EXTRA_TEXT).orEmpty()
        val one = intent.getCharSequenceExtra(Intent.EXTRA_TEXT)
        return (many + listOfNotNull(one)).joinToString("\n").take(MAX_TEXT)
    }

    private fun note(text: String) = Toast.makeText(this, text, Toast.LENGTH_SHORT).show()

    private companion object {
        const val MAX_TEXT = 500_000
    }
}
