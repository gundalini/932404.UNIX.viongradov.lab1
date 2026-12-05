#define _POSIX_C_SOURCE 200809L

#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

typedef struct Event {
    int id;
    char text[128];
    int *payload;
} Event;

typedef struct {
    pthread_mutex_t mutex;
    pthread_cond_t cond;
    int ready;
    int stopping;
    Event *event;
} Monitor;

typedef struct {
    Monitor *mon;
    int count;
} ProducerArgs;

static int monitor_init(Monitor *m)
{
    if (pthread_mutex_init(&m->mutex, NULL) != 0) {
        return -1;
    }
    if (pthread_cond_init(&m->cond, NULL) != 0) {
        pthread_mutex_destroy(&m->mutex);
        return -1;
    }
    m->ready = 0;
    m->stopping = 0;
    m->event = NULL;
    return 0;
}

static void monitor_destroy(Monitor *m)
{
    if (m->event != NULL) {
        free(m->event->payload);
        free(m->event);
        m->event = NULL;
    }
    pthread_mutex_destroy(&m->mutex);
    pthread_cond_destroy(&m->cond);
}

static void sleep_one_second(void)
{
    struct timespec remaining = { .tv_sec = 1, .tv_nsec = 0 };

    while (nanosleep(&remaining, &remaining) == -1) {
        if (errno != EINTR) {
            break;
        }
    }
}

static int monitor_provide(Monitor *m, Event *event)
{
    pthread_mutex_lock(&m->mutex);
    while (m->ready && !m->stopping) {
        pthread_cond_wait(&m->cond, &m->mutex);
    }
    if (m->stopping) {
        pthread_mutex_unlock(&m->mutex);
        return 0;
    }
    m->event = event;
    m->ready = 1;
    printf("Поставщик:  событие #%d отправлено (%s, ptr=%p)\n",
           event->id, event->text, (void *)event);
    fflush(stdout);
    pthread_cond_signal(&m->cond);
    pthread_mutex_unlock(&m->mutex);
    return 1;
}

static Event *monitor_consume(Monitor *m)
{
    Event *event;

    pthread_mutex_lock(&m->mutex);
    while (!m->ready && !m->stopping) {
        pthread_cond_wait(&m->cond, &m->mutex);
    }
    if (m->stopping && !m->ready) {
        pthread_mutex_unlock(&m->mutex);
        return NULL;
    }
    event = m->event;
    m->event = NULL;
    m->ready = 0;
    printf("Потребитель: событие #%d получено и обработано", event->id);
    if (event->payload != NULL) {
        printf(" (payload=%d)", *event->payload);
    }
    printf(" ptr=%p\n", (void *)event);
    fflush(stdout);
    pthread_cond_signal(&m->cond);
    pthread_mutex_unlock(&m->mutex);
    return event;
}

static void monitor_stop(Monitor *m)
{
    pthread_mutex_lock(&m->mutex);
    m->stopping = 1;
    pthread_cond_broadcast(&m->cond);
    pthread_mutex_unlock(&m->mutex);
}

static void *producer(void *arg)
{
    ProducerArgs *args = arg;
    Monitor *m = args->mon;
    int i;

    for (i = 1; i <= args->count; ++i) {
        Event *event;

        sleep_one_second();

        event = malloc(sizeof(*event));
        if (event == NULL) {
            perror("malloc");
            break;
        }
        event->id = i;
        snprintf(event->text, sizeof(event->text), "event-%d", i);
        event->payload = malloc(sizeof(*event->payload));
        if (event->payload != NULL) {
            *event->payload = i * i;
        }

        if (!monitor_provide(m, event)) {
            free(event->payload);
            free(event);
            break;
        }
    }

    monitor_stop(m);
    return NULL;
}

static void *consumer(void *arg)
{
    Monitor *m = arg;

    for (;;) {
        Event *event = monitor_consume(m);

        if (event == NULL) {
            break;
        }
        free(event->payload);
        free(event);
    }

    printf("Потребитель: работа завершена\n");
    fflush(stdout);

    return NULL;
}

int main(int argc, char **argv)
{
    Monitor monitor;
    ProducerArgs args;
    pthread_t producer_thread;
    pthread_t consumer_thread;
    int count = 5;

    if (argc > 1) {
        count = atoi(argv[1]);
        if (count <= 0) {
            count = 5;
        }
    }

    if (monitor_init(&monitor) != 0) {
        fprintf(stderr, "monitor_init failed\n");
        return 1;
    }
    args.mon = &monitor;
    args.count = count;

    if (pthread_create(&consumer_thread, NULL, consumer, &monitor) != 0) {
        perror("pthread_create consumer");
        monitor_destroy(&monitor);
        return 1;
    }

    if (pthread_create(&producer_thread, NULL, producer, &args) != 0) {
        perror("pthread_create producer");
        monitor_stop(&monitor);
        pthread_join(consumer_thread, NULL);
        monitor_destroy(&monitor);
        return 1;
    }

    pthread_join(producer_thread, NULL);
    pthread_join(consumer_thread, NULL);

    monitor_destroy(&monitor);
    printf("Главный поток: монитор уничтожен, программа завершена\n");

    return 0;
}
