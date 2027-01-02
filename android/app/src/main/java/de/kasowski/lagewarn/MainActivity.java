package de.kasowski.lagewarn;

import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.os.Build;
import android.os.Bundle;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import org.json.JSONArray;
import org.json.JSONObject;

/** Anzeige der Webseite; langes Drücken zeigt das lokal gespeicherte Protokoll (offline). */
public class MainActivity extends Activity {
    static final String URL = "https://v53970.1blu.de/lagewarn/";

    String url() {
        String u = getSharedPreferences("lagewarn", MODE_PRIVATE).getString("server_url", "");
        return (u != null && u.trim().length() > 8) ? u.trim() : URL;
    }
    WebView web;
    boolean zeigeLog = false;

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        web = new WebView(this);
        web.setBackgroundColor(0xFF0D1117);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setCacheMode(WebSettings.LOAD_DEFAULT);
        String appVer = "?";
        try {
            appVer = getPackageManager().getPackageInfo(getPackageName(), 0).versionName;
        } catch (Exception e) { }
        // Version aus dem Paket, nicht fest verdrahtet (Logs zeigen so die echte Version)
        s.setUserAgentString(s.getUserAgentString() + " Lagewarn/" + appVer);
        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView v, android.webkit.WebResourceRequest r) {
                if (r.getUrl() != null && "lagewarn".equals(r.getUrl().getScheme())) {
                    zeigeServerDialog();
                    return true;
                }
                return false;
            }
        });
        web.setOnLongClickListener(v -> {
            zeigeLog = true;
            web.loadDataWithBaseURL("https://lagewarn.local/", protokollHtml(), "text/html", "utf-8", null);
            return true;
        });
        setContentView(web);
        web.loadUrl(url());

        if (Build.VERSION.SDK_INT >= 33) {
            requestPermissions(new String[]{android.Manifest.permission.POST_NOTIFICATIONS}, 1);
        }
        Intent i = new Intent(this, AlarmService.class);
        if (Build.VERSION.SDK_INT >= 26) startForegroundService(i); else startService(i);
    }

    @Override
    public void onBackPressed() {
        if (zeigeLog) {
            zeigeLog = false;
            web.loadUrl(url());
            return;
        }
        super.onBackPressed();
    }

    /** Server-Adresse aendern (fuer eine eigene Instanz oder ein zweites Geraet). */
    void zeigeServerDialog() {
        final android.widget.EditText feld = new android.widget.EditText(this);
        feld.setText(url());
        feld.setHint("https://meinserver/lagewarn/");
        new android.app.AlertDialog.Builder(this)
                .setTitle("Server-Adresse")
                .setMessage("Adresse der Lagewarn-Instanz (mit https:// und /lagewarn/ am Ende). Leer = Standard.")
                .setView(feld)
                .setPositiveButton("Speichern", (d, w) -> {
                    String neu = feld.getText().toString().trim();
                    getSharedPreferences("lagewarn", MODE_PRIVATE).edit().putString("server_url", neu).apply();
                    zeigeLog = false;
                    web.loadUrl(url());
                })
                .setNegativeButton("Abbrechen", null)
                .setNeutralButton("Standard", (d, w) -> {
                    getSharedPreferences("lagewarn", MODE_PRIVATE).edit().remove("server_url").apply();
                    zeigeLog = false;
                    web.loadUrl(url());
                })
                .show();
    }

    /** Lokales Protokoll der letzten Warnstufen — funktioniert auch ohne Netz. */
    String protokollHtml() {
        StringBuilder sb = new StringBuilder();
        sb.append("<html><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>")
          .append("<style>body{background:#0d1117;color:#e6edf3;font-family:sans-serif;padding:12px}")
          .append("h1{font-size:1.05rem;text-transform:uppercase;letter-spacing:.05em}")
          .append(".z{border-bottom:1px solid #21262d;padding:8px 0;font-size:.85rem}")
          .append(".s{font-weight:700}.m{color:#8b949e;font-size:.75rem}")
          .append("</style></head><body><h1>Lokal gespeicherter Verlauf</h1><div class='m'>Langes Drücken beendet die Ansicht</div>");
        SharedPreferences p = getSharedPreferences("lagewarn", MODE_PRIVATE);
        String[] farben = {"#2ea043", "#d29922", "#f0883e", "#e5534b", "#ff4d6d"};
        try {
            JSONArray arr = new JSONArray(p.getString("log", "[]"));
            for (int i = arr.length() - 1; i >= 0; i--) {
                JSONObject o = arr.getJSONObject(i);
                int st = Math.max(0, Math.min(4, o.optInt("stufe", 0)));
                sb.append("<div class='z'><span class='s' style='color:").append(farben[st]).append("'>Stufe ")
                  .append(st).append(" · ").append(o.optString("text", "")).append("</span>")
                  .append("<div class='m'>").append(o.optString("zeit", "")).append("</div></div>");
            }
        } catch (Exception e) {
            sb.append("<p>Kein Protokoll</p>");
        }
        sb.append("<p style='margin-top:18px'><a style='color:#58a6ff' href='lagewarn://settings'>Server-Adresse ändern</a></p>");
        sb.append("</body></html>");
        return sb.toString();
    }
}
