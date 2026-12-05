using UnityEngine;

public class EventObject : MonoBehaviour
{
    [Header("Asset Data")]
    [SerializeField] private Texture2D hdjpeg;

    // Public property so the Searcher can safely fetch it
    public Texture2D HdJpeg => hdjpeg;
}