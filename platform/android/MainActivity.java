package io.github.nelionix.transcriber;

import android.app.*;
import android.content.*;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Bundle;
import android.view.*;
import android.widget.*;
import java.io.*;
import java.nio.file.*;
import java.security.*;
import java.util.concurrent.*;

public final class MainActivity extends Activity {
    private static final String BASE = "https://huggingface.co/istupakov/gigaam-v3-onnx/resolve/7f6d12bba540bd0b3bb1c198ad18d7e5b0f043c2/";
    private static final String MODEL = "v3_e2e_ctc.int8.onnx", VOCAB = "v3_e2e_ctc_vocab.txt";
    private static final String MODEL_HASH = "2e3fcb7a7b66030336fd10c2fcfb033bd1dc7e1bf238fe5cfd83b1d0cfc9d28e";
    private static final String VOCAB_HASH = "142de7570b3de5b3035ce111a89c228e80e6085273731d944093ddf24fa539cd";
    private static final int IMPORT=1, AUDIO=2, SAVE=3;
    private static final int INK=0xff201c2b, ACCENT=0xff5d3dcc;
    private final ExecutorService worker=Executors.newSingleThreadExecutor();
    private LinearLayout layout;
    private Button pick, transcribe, save, stop;
    private TextView status, transcript;
    private volatile Thread active;
    private volatile boolean cancelled;
    private Path model,vocab;

    private int dp(int value) { return Math.round(value*getResources().getDisplayMetrics().density); }
    private TextView label(String value,int size,int color) {
        TextView text=new TextView(this);
        text.setText(value);
        text.setTextColor(color);
        text.setTextSize(size);
        text.setLineSpacing(dp(2),1);
        text.setPadding(0,dp(8),0,dp(8));
        layout.addView(text);
        return text;
    }
    private Button action(String name,boolean primary,View.OnClickListener handler) {
        Button b=new Button(this);
        b.setText(name);
        b.setAllCaps(false);
        b.setTextSize(15);
        b.setTextColor(primary?Color.WHITE:ACCENT);
        GradientDrawable bg=new GradientDrawable();
        bg.setColor(primary?ACCENT:0xffeeeafa);
        bg.setCornerRadius(dp(14));
        b.setBackground(bg);
        b.setOnClickListener(handler);
        LinearLayout.LayoutParams lp=new LinearLayout.LayoutParams(-1,-2);
        lp.bottomMargin=dp(8);
        layout.addView(b,lp);
        return b;
    }
    private void update(boolean busy,String message) {
        boolean ready=Files.isRegularFile(model) && Files.isRegularFile(vocab);
        pick.setEnabled(!busy);
        transcribe.setEnabled(ready&&!busy);
        transcribe.setAlpha(ready&&!busy?1f:.45f);
        save.setVisibility(!busy&&transcript.length()>0?View.VISIBLE:View.GONE);
        stop.setVisibility(busy?View.VISIBLE:View.GONE);
        status.setText(message!=null?message:ready?"Модель готова. Аудио останется на телефоне.":
            "Для первого запуска выберите оба файла модели. Можно импортировать их по одному.");
    }
    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        model=getFilesDir().toPath().resolve(MODEL);
        vocab=getFilesDir().toPath().resolve(VOCAB);
        ScrollView scroll=new ScrollView(this);
        scroll.setFitsSystemWindows(true);
        scroll.setBackgroundColor(0xfffaf9fc);
        layout=new LinearLayout(this);
        layout.setOrientation(LinearLayout.VERTICAL);
        layout.setPadding(dp(22),dp(26),dp(22),dp(32));
        scroll.addView(layout);
        setContentView(scroll);
        label("TRANSCRIBER    /    2.0",13,ACCENT).setTypeface(Typeface.DEFAULT_BOLD);
        label("Расшифровка",30,INK).setTypeface(Typeface.DEFAULT_BOLD);
        label("GigaAM v3 E2E CTC   ·   INT8   ·   Русский",15,ACCENT);
        status=label("",16,INK);
        transcribe=action("Выбрать аудиозапись",true,v->choose(AUDIO));
        stop=action("Остановить",false,v->{
            cancelled=true;
            Thread t=active;
            if(t!=null) t.interrupt();
        });
        save=action("Сохранить текст",false,v->choose(SAVE));
        transcript=label("",18,INK);
        transcript.setTextIsSelectable(true);
        transcript.setSaveEnabled(false);
        label("Файлы модели",19,INK).setTypeface(Typeface.DEFAULT_BOLD);
        pick=action("Импортировать с устройства",false,v->choose(IMPORT));
        label("Если файлов ещё нет, откройте ссылки в браузере. Источник — istupakov на Hugging Face. Приложение проверит SHA-256.",14,INK);
        action("Веса  ·  225 МБ  ↗",false,v->download(MODEL));
        action("Словарь  ·  2 КБ  ↗",false,v->download(VOCAB));
        label("Сеть приложению недоступна. Выбирайте локальные документы. До сохранения текст хранится в памяти, оставьте окно открытым.",14,INK);
        update(false,null);
    }

    private void download(String file) {
        try { startActivity(new Intent(Intent.ACTION_VIEW,Uri.parse(BASE+file+"?download=true"))); }
        catch(ActivityNotFoundException e) { status.setText("Нет браузера. Импортируйте локальные файлы."); }
    }
    private void choose(int code) {
        Intent intent = new Intent(code==SAVE?Intent.ACTION_CREATE_DOCUMENT:Intent.ACTION_OPEN_DOCUMENT);
        intent.addCategory(Intent.CATEGORY_OPENABLE);
        intent.putExtra(Intent.EXTRA_LOCAL_ONLY,true);
        intent.setType(code==SAVE?"text/plain":"*/*");
        if(code==IMPORT) intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE,true);
        if(code==SAVE) intent.putExtra(Intent.EXTRA_TITLE,"Расшифровка.txt");
        try { startActivityForResult(intent,code); }
        catch(ActivityNotFoundException e) { status.setText("Нет системного приложения для выбора файлов."); }
    }
    private void install(Uri uri) throws Exception {
        Path tmp=Files.createTempFile(getFilesDir().toPath(),"import",".part");
        try {
            MessageDigest hash=MessageDigest.getInstance("SHA-256");
            try(InputStream in=getContentResolver().openInputStream(uri);
                OutputStream out=Files.newOutputStream(tmp)) {
                byte[] buf=new byte[65536];
                long total=0;
                for(int n;(n=in.read(buf))!=-1;) {
                    if(cancelled) return;
                    if((total+=n)>224893347L) throw new IOException();
                    hash.update(buf,0,n);
                    out.write(buf,0,n);
                }
            }
            StringBuilder hex=new StringBuilder();
            for(byte b:hash.digest()) hex.append(String.format(java.util.Locale.ROOT,"%02x",b&255));
            String digest=hex.toString();
            if(!MODEL_HASH.equals(digest)&&!VOCAB_HASH.equals(digest)) throw new IOException();
            Files.move(tmp,MODEL_HASH.equals(digest)?model:vocab,StandardCopyOption.REPLACE_EXISTING);
        } finally { Files.deleteIfExists(tmp); }
    }
    private byte[] graph() throws IOException {
        try(InputStream input=getAssets().open("gigaam_v4.onnx")) {
            ByteArrayOutputStream data=new ByteArrayOutputStream();
            byte[] buf=new byte[8192];
            for(int n;(n=input.read(buf))!=-1;) data.write(buf,0,n);
            return data.toByteArray();
        }
    }

    @Override protected void onActivityResult(int code,int result,Intent data) {
        super.onActivityResult(code,result,data);
        if(result!=RESULT_OK || data==null) return;
        Uri uri=data.getData();
        if(code==AUDIO) transcript.setText("");
        String text=transcript.getText().toString();
        update(true,code==IMPORT?"Проверяем файлы…":code==AUDIO?"Распознаём на устройстве…":"Сохраняем…");
        cancelled=false;
        worker.execute(()->{
            active=Thread.currentThread();
            String message=null;
            try {
                if(code==IMPORT) {
                    ClipData files=data.getClipData();
                    if(files==null) install(uri);
                    else for(int i=0;i<files.getItemCount()&&!cancelled;i++) install(files.getItemAt(i).getUri());
                } else if(code==AUDIO) {
                    try(Recognizer engine=new Recognizer(model.toString(),graph(),Files.readAllLines(vocab))) {
                        new Audio(engine,part->runOnUiThread(()->{
                            if(!isDestroyed()&&!cancelled) transcript.append(part);
                        })).decode(this,uri);
                    }
                } else if(code==SAVE) {
                    try(OutputStream out=getContentResolver().openOutputStream(uri,"wt")) {
                        out.write(text.getBytes(java.nio.charset.StandardCharsets.UTF_8));
                    }
                    message="Текст сохранён";
                }
            } catch(Exception | LinkageError error) {
                message=code==IMPORT?"Проверьте версию и контрольные суммы файлов.":
                    code==AUDIO?"Проверьте кодек записи и свободную память. Попробуйте M4A (AAC) или WAV.":"Не удалось записать файл.";
            } finally {
                active=null;
                String end=message;
                runOnUiThread(()->{
                    if(!isDestroyed()) update(false,cancelled?"Остановлено":end!=null?end:
                        code!=AUDIO?null:transcript.length()==0?"Речь не найдена":"Расшифровка готова");
                });
            }
        });
    }
    @Override protected void onDestroy() {
        cancelled=true;
        worker.shutdownNow();
        super.onDestroy();
    }
}
