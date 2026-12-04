package vn.hgvm.tvproto

import android.content.Intent
import android.graphics.Color
import android.os.Bundle
import android.util.TypedValue
import android.view.Gravity
import android.view.ViewGroup
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import androidx.annotation.OptIn
import androidx.appcompat.app.AppCompatActivity
import androidx.media3.common.util.UnstableApi
import org.json.JSONObject
import kotlin.concurrent.thread

/** Danh sách phim mẫu. Mỗi phim: Phát (tự chọn remux/chuyển mã), Chuyển mã, Tự kiểm tra tua 20 lần. */
class MainActivity : AppCompatActivity() {
    private lateinit var list: LinearLayout
    private lateinit var status: TextView

    @OptIn(UnstableApi::class)
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(Color.rgb(18, 18, 18))
            setPadding(64, 40, 64, 40)
        }
        root.addView(TextView(this).apply {
            text = "HGVM TV – thử nghiệm GĐ0 (HLS + AES-128)"
            setTextColor(Color.WHITE); setTextSize(TypedValue.COMPLEX_UNIT_SP, 24f)
        })
        status = TextView(this).apply { setTextColor(Color.LTGRAY); text = "Server: ${Api.base}" }
        root.addView(status)
        list = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        root.addView(ScrollView(this).apply { addView(list) },
            LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f))
        setContentView(root)

        // Điều khiển từ xa qua adb (chỉ bản thử nghiệm):
        // am start -n vn.hgvm.tvproto/.MainActivity --es sample robocop --es mode auto --ez auto true
        intent.getStringExtra("sample")?.let { sample ->
            startActivity(Intent(this, PlayerActivity::class.java)
                .putExtra("sample", sample).putExtra("mode", intent.getStringExtra("mode") ?: "auto")
                .putExtra("auto", intent.getBooleanExtra("auto", false))
                .putExtra("label", intent.getStringExtra("label") ?: sample))
        }

        thread {
            // gửi khả năng thiết bị một lần mỗi lần mở app
            val caps = try { Caps.probe(this) } catch (e: Exception) { JSONObject().put("error", e.toString()) }
            Api.report("caps", JSONObject().put("caps", caps))
            try {
                val arr = Api.samples()
                runOnUiThread {
                    status.text = "Server: ${Api.base} · ${arr.length()} phim mẫu · thiết bị: ${Caps.deviceName()}"
                    for (i in 0 until arr.length()) addSample(arr.getJSONObject(i))
                    list.getChildAt(0)?.let { (it as? LinearLayout)?.getChildAt(1)?.requestFocus() }
                }
            } catch (e: Exception) {
                runOnUiThread { status.text = "Không kết nối được ${Api.base}: ${e.message}" }
            }
        }
    }

    private fun addSample(s: JSONObject) {
        val row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL; setPadding(0, 12, 0, 12) }
        row.addView(TextView(this).apply {
            text = s.getString("label"); setTextColor(Color.WHITE); setTextSize(TypedValue.COMPLEX_UNIT_SP, 18f)
        }, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        fun btn(label: String, mode: String, auto: Boolean) = Button(this).apply {
            text = label
            setOnClickListener {
                startActivity(Intent(this@MainActivity, PlayerActivity::class.java)
                    .putExtra("sample", s.getString("id")).putExtra("mode", mode).putExtra("auto", auto)
                    .putExtra("label", s.getString("label")))
            }
        }
        row.addView(btn("Phát", "auto", false))
        row.addView(btn("Chuyển mã", "transcode", false))
        row.addView(btn("Tự kiểm tra", "auto", true))
        list.addView(row)
    }
}
