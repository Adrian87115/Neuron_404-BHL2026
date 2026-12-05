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

    // Code-subscribable C# event
    public event Action<EventObject, Texture2D> OnEventObjectEntered;

    public Texture2D FetchedHdJpeg => fetchedHdJpeg;

    // Fires when colliding with a Trigger collider (Is Trigger = true)
    private void OnTriggerEnter(Collider other)
    {
        HandleCollision(other.gameObject);
    }

    // Fires when colliding with a solid collider (Is Trigger = false)
    private void OnCollisionEnter(Collision collision)
    {
        HandleCollision(collision.gameObject);
    }

    private void HandleCollision(GameObject target)
    {
        if (target.TryGetComponent<EventObject>(out EventObject eventObj))
        {
            FetchHdJpeg(eventObj);
        }
    }

    private void FetchHdJpeg(EventObject eventObj)
    {
        fetchedHdJpeg = eventObj.HdJpeg;

        // Trigger both C# and Inspector events
        OnEventObjectEntered?.Invoke(eventObj, fetchedHdJpeg);
        OnHdJpegFetched?.Invoke(fetchedHdJpeg);

        Debug.Log($"{gameObject.name} fetched hdjpeg ({fetchedHdJpeg?.name ?? "null"}) from {eventObj.name}");
    }
}