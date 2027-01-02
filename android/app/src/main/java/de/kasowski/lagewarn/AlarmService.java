package de.kasowski.lagewarn;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.content.SharedPreferences;
import android.os.IBinder;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStreamReader;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.Calendar;
import java.util.Date;
import java.util.Locale;

/**
 * Hintergrunddienst mit Server-Sent-Events: der Server schickt jede Änderung
 * sofort. Bei Verbindungsabbruch Alarm "Warnkette unterbrochen",
 * Stufe 2+ mit Wiederholungston bis Bestätigung.
 */
public class AlarmService extends Service {
    static final String HAUS = "https://v53970.1blu.de/lagewarn";
    static final String KANAL_ALARM = "lagewarn_alarm";
    static final String KANAL_STATUS = "lagewarn_status";
    static final String AKTION_BESTAETIGT = "de.kasowski.lagewarn.BESTAETIGT";
    static final int ID_STATUS = 1001, ID_ALARM = 1002, ID_STILLE = 1003;

    volatile boolean laeuft = true;
    volatile boolean gestartet = false;
    volatile boolean dauerAlarm = false;
    String alarmText = "", alarmTitel = "";
    int fehlversuche = 0;
    int letzteStufe = -1;
    int server = 0;
    long testalarmGesehen = 0;
    long naechsterWiederholton = 0;

    @Override
    public void onCreate() {
        super.onCreate();
        NotificationManager nm = getSystemService(NotificationManager.class);
        NotificationChannel a = new NotificationChannel(KANAL_ALARM, "Warnstufe", NotificationManager.IMPORTANCE_HIGH);
        a.enableVibration(true);
        a.setDescription("Alarm bei Stufenanstieg, Testalarm und Verbindungsabriss");
        nm.createNotificationChannel(a);
        NotificationChannel s = new NotificationChannel(KANAL_STATUS, "Daueranzeige", NotificationManager.IMPORTANCE_LOW);
        s.setDescription("Stille Daueranzeige der aktuellen Warnstufe");
        nm.createNotificationChannel(s);
        SharedPreferences p = getSharedPreferences("lagewarn", MODE_PRIVATE);
        letzteStufe = p.getInt("stufe", -1);
        testalarmGesehen = p.getLong("testalarm", 0);
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        if (intent != null && AKTION_BESTAETIGT.equals(intent.getAction())) {
            dauerAlarm = false;
            getSystemService(NotificationManager.class).cancel(ID_ALARM);
            return START_STICKY;
        }
        startForeground(ID_STATUS, baueStatus("Lage wird geladen", false));
        if (!gestartet) {
            gestartet = true;
            laeuft = true;
            new Thread(new Runnable() { public void run() { schleife(); } }).start();
            new Thread(new Runnable() { public void run() { tondienst(); } }).start();
        }
        return START_STICKY;
    }

    @Override
    public IBinder onBind(Intent intent) { return null; }

    @Override
    public void onDestroy() { laeuft = false; super.onDestroy(); }

    String basis() {
        String u = getSharedPreferences("lagewarn", MODE_PRIVATE).getString("server_url", "");
        return (u != null && u.trim().length() > 8) ? u.trim() : HAUS;
    }

    void schleife() {
        while (laeuft) {
            try {
                leseStrom();
                fehlversuche = 0;
            } catch (Exception e) {
                fehlversuche++;
                if (fehlversuche >= 2) {
                    stilleMelden();
                }
                try { Thread.sleep(fehlversuche >= 2 ? 15000 : 5000); } catch (InterruptedException ie) { break; }
            }
        }
    }

    void leseStrom() throws Exception {
        HttpURLConnection c = (HttpURLConnection) new URL(basis() + "/api/stream").openConnection();
        c.setConnectTimeout(8000);
        c.setReadTimeout(45000);
        c.setRequestProperty("Accept", "text/event-stream");
        c.setRequestProperty("Cache-Control", "no-store");
        try {
            if (c.getResponseCode() != 200) throw new IOException("HTTP " + c.getResponseCode());
            BufferedReader r = new BufferedReader(new InputStreamReader(c.getInputStream(), StandardCharsets.UTF_8));
            String zeile;
            long letzterEmpfang = System.currentTimeMillis();
            while (laeuft && (zeile = r.readLine()) != null) {
                if (zeile.startsWith("data:")) {
                    letzterEmpfang = System.currentTimeMillis();
                    fehlversuche = 0;
                    verarbeiten(zeile.substring(5).trim());
                }
            }
            if (System.currentTimeMillis() - letzterEmpfang > 50000) throw new IOException("Herzschlag fehlt");
            if (laeuft) throw new IOException("Strom beendet");
        } finally {
            c.disconnect();
        }
    }

    void verarbeiten(String json) {
        try {
            JSONObject d = new JSONObject(json);
            int stufe = d.getInt("stufe");
            String text = d.getString("stufe_text");
            String grund = grundText(d, stufe);
            NotificationManager nm = getSystemService(NotificationManager.class);
            String wo = "";
            nm.notify(ID_STATUS, baueStatus("Stufe " + stufe + " · " + text + wo + grund, false));
            nm.cancel(ID_STILLE);

            long testalarm = d.optLong("testalarm", 0);
            if (testalarm > testalarmGesehen) {
                testalarmGesehen = testalarm;
                getSharedPreferences("lagewarn", MODE_PRIVATE).edit().putLong("testalarm", testalarm).apply();
                loeseAlarm("Testalarm der Warnapp", "Das ist ein Test. Die Kette Server → Handy funktioniert.", true);
            }

            int vorher = letzteStufe;
            if (vorher >= 0 && stufe > vorher) {
                boolean nacht = inDerNacht();
                if (nacht && stufe < 2) {
                    // Nachtruhe: Stufe 1 bleibt still
                } else if (stufe >= 2) {
                    loeseAlarm("Warnstufe " + stufe + ": " + text,
                            grund.isEmpty() ? "Warnstufe gestiegen (vorher " + vorher + ")" : grund, true);
                } else {
                    loeseAlarm("Warnstufe " + stufe + ": " + text,
                            grund.isEmpty() ? "Lage verändert" : grund, false);
                }
            }
            letzteStufe = stufe;
            getSharedPreferences("lagewarn", MODE_PRIVATE).edit().putInt("stufe", stufe).apply();
            protokolliere(stufe, text);
            sendeWidget(stufe, text);
        } catch (Exception e) {
            // kaputte Nutzlast ignorieren
        }
    }

    void protokolliere(int stufe, String text) {
        try {
            SharedPreferences p = getSharedPreferences("lagewarn", MODE_PRIVATE);
            JSONArray arr = new JSONArray(p.getString("log", "[]"));
            JSONObject o = new JSONObject();
            o.put("stufe", stufe);
            o.put("text", text);
            o.put("zeit", new SimpleDateFormat("dd.MM. HH:mm", Locale.GERMAN).format(new Date()));
            JSONArray neu = new JSONArray();
            neu.put(o);
            for (int i = 0; i < arr.length() && neu.length() < 50; i++) neu.put(arr.get(i));
            p.edit().putString("log", neu.toString()).apply();
        } catch (Exception e) { }
    }

    boolean inDerNacht() {
        int h = Calendar.getInstance().get(Calendar.HOUR_OF_DAY);
        return h >= 23 || h < 7;
    }

    String grundText(JSONObject d, int stufe) {
        String best = "";
        int bestLv = stufe;
        try {
            JSONArray q = d.getJSONArray("quellen");
            for (int i = 0; i < q.length(); i++) {
                JSONObject o = q.getJSONObject(i);
                if (o.optBoolean("labor", false) || o.isNull("level")) continue;
                int lv = o.getInt("level");
                if (lv >= bestLv && lv >= 1) {
                    bestLv = lv;
                    best = o.optString("label", "") + ": " + o.optString("text", "");
                }
            }
        } catch (Exception e) { return best; }
        if (best.length() > 240) best = best.substring(0, 240) + " …";
        return best;
    }

    void loeseAlarm(String titel, String text, boolean mitTon) {
        alarmTitel = titel;
        alarmText = text;
        NotificationManager nm = getSystemService(NotificationManager.class);
        nm.notify(ID_ALARM, baueAlarm(titel, text, mitTon));
        if (mitTon) {
            dauerAlarm = true;
            naechsterWiederholton = System.currentTimeMillis() + 15000;
        }
    }

    void tondienst() {
        while (laeuft) {
            try { Thread.sleep(2000); } catch (InterruptedException e) { break; }
            if (dauerAlarm && System.currentTimeMillis() >= naechsterWiederholton) {
                naechsterWiederholton = System.currentTimeMillis() + 15000;
                getSystemService(NotificationManager.class).notify(ID_ALARM, baueAlarm(alarmTitel, alarmText, true));
            }
        }
    }

    Notification baueAlarm(String titel, String text, boolean mitTon) {
        Intent o = new Intent(this, MainActivity.class);
        o.setFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        PendingIntent pi = PendingIntent.getActivity(this, 0, o, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        Intent b = new Intent(this, AlarmService.class);
        b.setAction(AKTION_BESTAETIGT);
        PendingIntent bp = PendingIntent.getService(this, 1, b, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        Notification.Builder nb = new Notification.Builder(this, KANAL_ALARM)
                .setSmallIcon(mitTon ? android.R.drawable.ic_dialog_alert : android.R.drawable.ic_menu_info_details)
                .setContentTitle(titel)
                .setContentText(text)
                .setStyle(new Notification.BigTextStyle().bigText(text))
                .setAutoCancel(false)
                .setContentIntent(pi)
                .addAction(new Notification.Action.Builder(null, "Bestätigt", bp).build());
        if (mitTon) nb.setDefaults(Notification.DEFAULT_ALL).setVibrate(new long[]{0, 500, 300, 500});
        return nb.build();
    }

    /** Prueft, ob ueberhaupt Internet da ist (dann liegt es am Server) oder der Anschluss stoert. */
    boolean internetDa() {
        try {
            java.net.HttpURLConnection c = (java.net.HttpURLConnection)
                    new java.net.URL("https://www.google.com/generate_204").openConnection();
            c.setConnectTimeout(6000);
            c.setReadTimeout(6000);
            int code = c.getResponseCode();
            c.disconnect();
            return code == 204 || code == 200;
        } catch (Exception e) {
            return false;
        }
    }

    void stilleMelden() {
        NotificationManager nm = getSystemService(NotificationManager.class);
        boolean netz = internetDa();
        String t = netz
                ? "Seit rund einer Minute kein Lebenszeichen des Warnservers. Der Anschluss selbst geht (Internet erreichbar) – also liegt es am Server."
                : "Kein Internet erreichbar und kein Lebenszeichen des Warnservers. Ursache ist wohl der eigene Anschluss (WLAN/Mobilfunk) oder ein groesseres Netzproblem.";
        Notification.Builder b = new Notification.Builder(this, KANAL_ALARM)
                .setSmallIcon(android.R.drawable.stat_notify_error)
                .setContentTitle("Warnkette unterbrochen")
                .setContentText(t)
                .setStyle(new Notification.BigTextStyle().bigText(t))
                .setDefaults(Notification.DEFAULT_ALL)
                .setAutoCancel(true);
        nm.notify(ID_STILLE, b.build());
        nm.notify(ID_STATUS, baueStatus(netz ? "Kein Lebenszeichen (Server oder Netz)" : "Kein Lebenszeichen (Anschluss stoert)", true));
    }

    Notification baueStatus(String text, boolean wichtig) {
        Intent o = new Intent(this, MainActivity.class);
        PendingIntent pi = PendingIntent.getActivity(this, 0, o, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
        String jetzt = new SimpleDateFormat("HH:mm", Locale.GERMAN).format(new Date());
        return new Notification.Builder(this, KANAL_STATUS)
                .setSmallIcon(wichtig ? android.R.drawable.stat_notify_error : android.R.drawable.ic_menu_compass)
                .setContentTitle("Lagewarn " + jetzt)
                .setContentText(text)
                .setStyle(new Notification.BigTextStyle().bigText(text))
                .setOngoing(true)
                .setContentIntent(pi)
                .build();
    }

    void sendeWidget(int stufe, String text) {
        try {
            Intent i = new Intent(this, LagewarnWidget.class);
            i.setAction(LagewarnWidget.AKTION);
            i.putExtra("stufe", stufe);
            i.putExtra("text", stufe >= 0 ? "Stufe " + stufe + " · " + text : text);
            sendBroadcast(i);
        } catch (Exception e) { }
    }
}