package com.coreassistant.app

import android.content.Context
import androidx.health.connect.client.HealthConnectClient
import androidx.health.connect.client.permission.HealthPermission
import androidx.health.connect.client.records.ActiveCaloriesBurnedRecord
import androidx.health.connect.client.records.BloodPressureRecord
import androidx.health.connect.client.records.ExerciseSessionRecord
import androidx.health.connect.client.records.HeartRateRecord
import androidx.health.connect.client.records.HeartRateVariabilityRmssdRecord
import androidx.health.connect.client.records.OxygenSaturationRecord
import androidx.health.connect.client.records.Record
import androidx.health.connect.client.records.RespiratoryRateRecord
import androidx.health.connect.client.records.RestingHeartRateRecord
import androidx.health.connect.client.records.SleepSessionRecord
import androidx.health.connect.client.records.StepsRecord
import androidx.health.connect.client.records.WeightRecord
import androidx.health.connect.client.request.ReadRecordsRequest
import androidx.health.connect.client.time.TimeRangeFilter
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingPeriodicWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.PeriodicWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.ExistingWorkPolicy
import androidx.work.WorkerParameters
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import java.time.Duration
import java.time.Instant
import java.util.concurrent.TimeUnit
import kotlin.reflect.KClass

/**
 * Health Connect -> server. Samsung Health, Google Fit, Zepp, Mi Fitness… write into Health
 * Connect; we read it (on demand and hourly in the background) and post raw samples to
 * /api/v1/vitals/ingest. The server dedupes by uid, so overlapping windows are harmless.
 */
object Health {
    const val HC_PACKAGE = "com.google.android.apps.healthdata"
    private const val CHUNK = 2000
    private val OVERLAP: Duration = Duration.ofDays(3) // watches sync late
    private val WINDOW: Duration = Duration.ofDays(15)

    private class Type(val key: String, val cls: KClass<out Record>)

    private val TYPES = listOf(
        Type("hr", HeartRateRecord::class),
        Type("rest_hr", RestingHeartRateRecord::class),
        Type("hrv", HeartRateVariabilityRmssdRecord::class),
        Type("steps", StepsRecord::class),
        Type("sleep", SleepSessionRecord::class),
        Type("spo2", OxygenSaturationRecord::class),
        Type("resp", RespiratoryRateRecord::class),
        Type("weight", WeightRecord::class),
        Type("bp", BloodPressureRecord::class),
        Type("exercise", ExerciseSessionRecord::class),
        Type("calories", ActiveCaloriesBurnedRecord::class),
    )
    val READ: Set<String> = TYPES.map { HealthPermission.getReadPermission(it.cls) }.toSet()
    const val BACKGROUND = HealthPermission.PERMISSION_READ_HEALTH_DATA_IN_BACKGROUND
    const val HISTORY = HealthPermission.PERMISSION_READ_HEALTH_DATA_HISTORY
    val ALL: Set<String> = READ + BACKGROUND + HISTORY

    /** "" when idle, otherwise what the sync is doing (shown on the Health screen). */
    val progress = MutableStateFlow("")
    /** Error of the last sync ("" if it went fine). */
    val lastError = MutableStateFlow("")
    /** Bumped after every finished sync: screens reload what the server has. */
    val finished = MutableStateFlow(0)
    private val lock = Mutex()

    fun status(ctx: Context): Int = HealthConnectClient.getSdkStatus(ctx, HC_PACKAGE)
    fun available(ctx: Context) = status(ctx) == HealthConnectClient.SDK_AVAILABLE

    suspend fun granted(ctx: Context): Set<String> =
        if (!available(ctx)) emptySet()
        else HealthConnectClient.getOrCreate(ctx).permissionController.getGrantedPermissions()

    fun schedule(ctx: Context) {
        val wm = WorkManager.getInstance(ctx)
        if (!Prefs.healthEnabled) { wm.cancelUniqueWork("health-sync"); return }
        val net = Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()
        wm.enqueueUniquePeriodicWork("health-sync", ExistingPeriodicWorkPolicy.KEEP,
            PeriodicWorkRequestBuilder<HealthWorker>(1, TimeUnit.HOURS).setConstraints(net).build())
    }

    /** Sync now in the background (survives leaving the screen). */
    fun syncSoon(ctx: Context) {
        val net = Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build()
        WorkManager.getInstance(ctx).enqueueUniqueWork("health-sync-now", ExistingWorkPolicy.KEEP,
            OneTimeWorkRequestBuilder<HealthWorker>().setConstraints(net)
                .setBackoffCriteria(androidx.work.BackoffPolicy.LINEAR, 30, TimeUnit.SECONDS).build())
    }

    /** Returns how many new samples the server stored. */
    suspend fun sync(ctx: Context): Int = lock.withLock {
        try {
            doSync(ctx).also { lastError.value = "" }
        } catch (e: Exception) {
            lastError.value = e.message ?: e.javaClass.simpleName
            throw e
        } finally {
            progress.value = ""
            finished.value += 1
        }
    }

    private suspend fun doSync(ctx: Context): Int {
        val client = HealthConnectClient.getOrCreate(ctx)
        val granted = client.permissionController.getGrantedPermissions()
        val now = Instant.now()
        val firstFrom = now.minus(if (HISTORY in granted) Duration.ofDays(365) else Duration.ofDays(29))
        var added = 0
        for ((i, t) in TYPES.withIndex()) {
            if (HealthPermission.getReadPermission(t.cls) !in granted) continue
            val since = Prefs.healthSince(t.key)
            var from = if (since == 0L) firstFrom else maxOf(firstFrom, Instant.ofEpochMilli(since).minus(OVERLAP))
            val buf = ArrayList<JsonObject>()
            suspend fun flush() {
                for (part in buf.chunked(CHUNK)) {
                    added += Api.vitalsIngest(JsonArray(part)).long("added").toInt()
                }
                buf.clear()
            }
            while (from < now) {
                val to = minOf(from.plus(WINDOW), now)
                progress.value = "${i + 1}/${TYPES.size} · ${t.key} · ${from.toString().take(10)}"
                readRange(client, t.cls, from, to) { records ->
                    for (r in records) samples(t.key, r, buf)
                    if (buf.size >= CHUNK) flush()
                }
                flush()
                Prefs.setHealthSince(t.key, to.toEpochMilli()) // resume from here after a break
                from = to
            }
        }
        Prefs.healthLastSync = System.currentTimeMillis()
        return added
    }

    /**
     * Read [from, to). Some apps write malformed records (e.g. start == end) that make the
     * client throw for the whole request: then the range is halved down to an hour and only
     * that hour is skipped.
     */
    private suspend fun readRange(client: HealthConnectClient, cls: KClass<out Record>, from: Instant, to: Instant,
                                  onPage: suspend (List<Record>) -> Unit) {
        val pages = ArrayList<List<Record>>()
        try {
            var token: String? = null
            do {
                val res = client.readRecords(ReadRecordsRequest(cls, TimeRangeFilter.between(from, to),
                    pageSize = 1000, pageToken = token))
                pages += res.records
                token = res.pageToken
            } while (!token.isNullOrEmpty())
        } catch (e: IllegalArgumentException) {
            if (Duration.between(from, to) <= Duration.ofHours(1)) return // skip the broken hour
            val mid = from.plus(Duration.between(from, to).dividedBy(2))
            readRange(client, cls, from, mid, onPage)
            readRange(client, cls, mid, to, onPage)
            return
        }
        for (p in pages) onPage(p)
    }

    private fun sample(uid: String, kind: String, start: Instant, end: Instant?, value: Double,
                       source: String, value2: Double? = null, text: String = "") = buildJsonObject {
        put("uid", uid); put("kind", kind); put("start", start.toString())
        if (end != null) put("end", end.toString())
        put("value", value)
        if (value2 != null) put("value2", value2)
        if (text.isNotEmpty()) put("text", text)
        put("source", source)
    }

    private fun samples(kind: String, r: Record, out: MutableList<JsonObject>) {
        val id = r.metadata.id
        val src = r.metadata.dataOrigin.packageName
        when (r) {
            is HeartRateRecord -> r.samples.forEach {
                out += sample("hr:$id:${it.time.epochSecond}", kind, it.time, null, it.beatsPerMinute.toDouble(), src)
            }
            is RestingHeartRateRecord -> out += sample("rhr:$id", kind, r.time, null, r.beatsPerMinute.toDouble(), src)
            is HeartRateVariabilityRmssdRecord -> out += sample("hrv:$id", kind, r.time, null, r.heartRateVariabilityMillis, src)
            is StepsRecord -> out += sample("st:$id", kind, r.startTime, r.endTime, r.count.toDouble(), src)
            is SleepSessionRecord -> {
                out += sample("sl:$id", kind, r.startTime, r.endTime, 0.0, src, text = "session")
                r.stages.forEach {
                    out += sample("sl:$id:${it.startTime.epochSecond}", kind, it.startTime, it.endTime, 0.0, src,
                        text = STAGES[it.stage] ?: "unknown")
                }
            }
            is OxygenSaturationRecord -> out += sample("o2:$id", kind, r.time, null, r.percentage.value, src)
            is RespiratoryRateRecord -> out += sample("rr:$id", kind, r.time, null, r.rate, src)
            is WeightRecord -> out += sample("w:$id", kind, r.time, null, r.weight.inKilograms, src)
            is BloodPressureRecord -> out += sample("bp:$id", kind, r.time, null,
                r.systolic.inMillimetersOfMercury, src, value2 = r.diastolic.inMillimetersOfMercury)
            is ExerciseSessionRecord -> out += sample("ex:$id", kind, r.startTime, r.endTime, 0.0, src,
                text = (EXERCISES[r.exerciseType] ?: r.title?.take(40) ?: "тренировка"))
            is ActiveCaloriesBurnedRecord -> out += sample("cal:$id", kind, r.startTime, r.endTime,
                r.energy.inKilocalories, src)
        }
    }

    private val STAGES = mapOf(
        SleepSessionRecord.STAGE_TYPE_AWAKE to "awake",
        SleepSessionRecord.STAGE_TYPE_AWAKE_IN_BED to "awake",
        SleepSessionRecord.STAGE_TYPE_OUT_OF_BED to "out_of_bed",
        SleepSessionRecord.STAGE_TYPE_SLEEPING to "sleeping",
        SleepSessionRecord.STAGE_TYPE_LIGHT to "light",
        SleepSessionRecord.STAGE_TYPE_DEEP to "deep",
        SleepSessionRecord.STAGE_TYPE_REM to "rem",
    )

    private val EXERCISES = mapOf(
        ExerciseSessionRecord.EXERCISE_TYPE_RUNNING to "бег",
        ExerciseSessionRecord.EXERCISE_TYPE_RUNNING_TREADMILL to "бег на дорожке",
        ExerciseSessionRecord.EXERCISE_TYPE_WALKING to "ходьба",
        ExerciseSessionRecord.EXERCISE_TYPE_HIKING to "поход",
        ExerciseSessionRecord.EXERCISE_TYPE_BIKING to "велосипед",
        ExerciseSessionRecord.EXERCISE_TYPE_BIKING_STATIONARY to "велотренажёр",
        ExerciseSessionRecord.EXERCISE_TYPE_SWIMMING_POOL to "плавание",
        ExerciseSessionRecord.EXERCISE_TYPE_SWIMMING_OPEN_WATER to "плавание",
        ExerciseSessionRecord.EXERCISE_TYPE_STRENGTH_TRAINING to "силовая",
        ExerciseSessionRecord.EXERCISE_TYPE_WEIGHTLIFTING to "штанга",
        ExerciseSessionRecord.EXERCISE_TYPE_HIGH_INTENSITY_INTERVAL_TRAINING to "интервальная",
        ExerciseSessionRecord.EXERCISE_TYPE_YOGA to "йога",
        ExerciseSessionRecord.EXERCISE_TYPE_PILATES to "пилатес",
        ExerciseSessionRecord.EXERCISE_TYPE_ELLIPTICAL to "эллипсоид",
        ExerciseSessionRecord.EXERCISE_TYPE_ROWING_MACHINE to "гребной тренажёр",
        ExerciseSessionRecord.EXERCISE_TYPE_DANCING to "танцы",
        ExerciseSessionRecord.EXERCISE_TYPE_SOCCER to "футбол",
        ExerciseSessionRecord.EXERCISE_TYPE_STRETCHING to "растяжка",
    )
}

class HealthWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
    override suspend fun doWork(): Result {
        if (!Prefs.paired || !Prefs.healthEnabled || !Health.available(applicationContext)) return Result.success()
        return try {
            Health.sync(applicationContext)
            Result.success()
        } catch (e: ApiError) {
            if (e.code == 0 && runAttemptCount < 5) Result.retry() else Result.failure()
        } catch (e: SecurityException) {
            Result.failure() // no background-read permission: synced when the app is opened
        } catch (e: Exception) {
            // Health Connect rate limits (stricter in the background) and binder hiccups:
            // progress is saved per window, so a retry continues where it stopped
            if (runAttemptCount < 8) Result.retry() else Result.failure()
        }
    }
}
