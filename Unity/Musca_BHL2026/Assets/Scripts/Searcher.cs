using System;
using UnityEngine;
using UnityEngine.Events;

public class Searcher : MonoBehaviour
{
    [Header("Fetched Data")]
    [SerializeField] private Texture2D fetchedHdJpeg;

    [Header("Events")]
    // Inspector-assignable event (e.g., to update a UI RawImage or Material)
    public UnityEvent<Texture2D> OnHdJpegFetched;

    // Code-subscribable C# event (DroneTrainingBridge listens to send the find to Python)
    public event Action<EventObject, Texture2D> OnEventObjectEntered;

    [Tooltip("Log every fetch to the Console.")]
    public bool logFetches = true;

    public Texture2D FetchedHdJpeg => fetchedHdJpeg;
    public EventObject LastFound { get; private set; }

    // Detection now happens in EventObject.OnTriggerEnter, which calls this.
    public void Fetch(EventObject eventObj)
    {
        if (eventObj == null) return;
        LastFound = eventObj;
        fetchedHdJpeg = eventObj.HdJpeg;

        // Trigger both C# and Inspector events
        OnEventObjectEntered?.Invoke(eventObj, fetchedHdJpeg);
        OnHdJpegFetched?.Invoke(fetchedHdJpeg);

        if (logFetches)
            Debug.Log($"{gameObject.name} fetched hdjpeg ({(fetchedHdJpeg != null ? fetchedHdJpeg.name : "null")}) from {eventObj.name}");
    }
}
