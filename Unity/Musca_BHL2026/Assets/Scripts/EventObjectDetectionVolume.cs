using UnityEngine;

// Upright trigger column created by EventObject. It lives on a child object kept level with
// the world (the event object itself may be rotated, e.g. an imported model) and forwards
// trigger hits to its EventObject.
public class EventObjectDetectionVolume : MonoBehaviour
{
    private EventObject owner;

    public static EventObjectDetectionVolume Create(EventObject owner, float radius, float height)
    {
        var go = new GameObject("DetectionVolume");
        go.layer = owner.gameObject.layer;
        go.transform.SetParent(owner.transform, false);
        go.transform.position = owner.transform.position;
        go.transform.rotation = Quaternion.identity;
        Vector3 s = owner.transform.lossyScale;
        go.transform.localScale = new Vector3(1f / Safe(s.x), 1f / Safe(s.y), 1f / Safe(s.z));  // ~unit world scale

        var c = go.AddComponent<CapsuleCollider>();
        c.isTrigger = true;
        c.direction = 1;                                   // along world up
        c.radius = radius;
        c.height = Mathf.Max(height, 2f * radius);
        c.center = new Vector3(0f, c.height / 2f - radius, 0f);   // from just below the object upwards

        var v = go.AddComponent<EventObjectDetectionVolume>();
        v.owner = owner;
        return v;
    }

    private void OnTriggerEnter(Collider other)
    {
        if (owner != null) owner.Detect(other);
    }

    private static float Safe(float x) => Mathf.Abs(x) > 1e-4f ? Mathf.Abs(x) : 1f;
}
